"""Destination and rollback evidence for additive configuration ownership."""
import base64
import sqlite3
import unittest
import zlib
from contextlib import contextmanager
from unittest.mock import patch

import db_households
import db_metering
import db_utility_configuration as configuration
from adapters.sqlite_households import SQLiteHouseholds
from application.household_storage import NewPaymentAccount
from composition import build_desktop_workflow
from core.catalog import ChargeKind, TariffComponentDefinition
from core.households import HouseholdError, MeasurementBinding, MeterCapability
from core.metering import MeasurementChannel, MeasurementStream
from core.service_catalogue import (
    ProviderOffering,
    ServiceType,
    TariffMeasurementRole,
    TariffPlan,
)
from core.service_presets import BUILT_IN_PRESETS
from db_migrations import _create_schema
from tests.legacy_services import (
    OfferedService,
    create_offered_plan,
    create_offered_service,
    create_preset_service,
    create_provider_offering,
    create_service_type,
)
from tests.metering_store import MeterStore


class UtilityConfigurationMigrationTests(unittest.TestCase):
    def setUp(self):
        self.conn = sqlite3.connect(':memory:')
        self.addCleanup(self.conn.close)
        self.conn.row_factory = sqlite3.Row
        self.conn.execute('CREATE TABLE readings(period TEXT PRIMARY KEY)')
        self.conn.execute('CREATE TABLE tariffs(key TEXT PRIMARY KEY)')
        _create_schema(self.conn)
        self.conn.commit()
        db_metering.initialize(self.conn)
        db_households.initialize(self.conn)

        @contextmanager
        def factory():
            yield self.conn
        self.store = SQLiteHouseholds(factory)
        self.meters = MeterStore(factory)

    def rows(self, table):
        return tuple(tuple(r) for r in self.conn.execute(f'SELECT * FROM {table} ORDER BY 1,2'))

    def snapshot(self):
        return tuple(self.conn.iterdump())

    def fixture(self):
        h = self.store.create_household('Home').household_id
        provider = self.store.create_supplier('Provider').supplier_id
        sa = self.store.create_supplier_account(h, provider, 'same number')
        account = self.store.create_account(h, 'Account', sa.supplier_account_id)
        plan = self.store.create_plan('water', 'Water', provider)
        self.meters.create_stream(MeasurementStream('stream', h, (MeasurementChannel('main', 'main', 'м³'),)))
        service = create_preset_service(self.store, h, 'water', 'Water', '2026-01', account.account_id, plan.plan_id, bindings=(('supply', 'stream', 'main'), ('drainage', 'stream', 'main')))
        return h, provider, account, plan, service

    def test_post_initialization_creation_activity_replacement_and_reopen(self):
        h, provider, account, plan, service = self.fixture()
        self.assertEqual(self.rows('utility_connections')[0][1:], (h, 'cold_water'))
        self.assertEqual(self.rows('utility_account_metadata'), ((account.account_id, h, account.supplier_account_id, provider, 'legacy'),))
        events = self.rows('utility_assignment_metadata')
        self.assertEqual(events[0][:3], (h, service.service_id, '2026-01'))
        self.assertEqual(events[0][4:], (account.account_id, plan.plan_id, 'legacy'))
        self.assertEqual({r[1:] for r in self.rows('utility_source_terms')}, {('supply', '2026-01', 'stream', 'main'), ('drainage', '2026-01', 'stream', 'main')})
        changed = self.store.set_activity(h, service.service_id, '2026-03', False, expected_revision=0)
        self.store.set_activity(h, service.service_id, '2026-03', True, expected_revision=changed.revision)
        self.assertEqual([r[2:4] for r in self.rows('utility_activity_metadata')], [('2026-01', 1), ('2026-03', 1)])
        before = self.snapshot()
        self.store.list_services(h)
        self.store.histories(h, service.service_id)
        self.assertEqual(self.snapshot(), before)
        db_households.initialize(self.conn)
        self.assertEqual(self.snapshot(), before)
        self.assertEqual(list(self.conn.execute('PRAGMA foreign_key_check')), [])

    def test_sync_failure_rolls_back_owner_and_projection_then_retry(self):
        h, _, _, _, service = self.fixture()
        before = self.snapshot()
        real = configuration.sync_service
        def fail(*args, **kwargs):
            real(*args, **kwargs)
            raise RuntimeError('injected after extension write')
        with patch.object(configuration, 'sync_service', side_effect=fail):
            with self.assertRaises(RuntimeError):
                self.store.set_activity(h, service.service_id, '2026-02', False, expected_revision=0)
        self.assertEqual(self.snapshot(), before)
        self.store.set_activity(h, service.service_id, '2026-02', False, expected_revision=0)
        self.assertEqual(len(self.rows('utility_activity_metadata')), 2)

    def test_repeated_initializer_validates_without_backfill(self):
        self.fixture()
        before = self.snapshot()
        with patch.object(configuration, 'backfill', side_effect=RuntimeError('unexpected backfill')):
            db_households.initialize(self.conn)
        self.assertEqual(self.snapshot(), before)

    def test_complete_atomic_explicit_setup_with_sum_and_shared_account(self):
        h, provider, account, _, _ = self.fixture()
        create_service_type(self.store, ServiceType('hot_water', 'Hot water', 'volume'))
        create_provider_offering(self.store, ProviderOffering('hot-offering', provider, 'hot_water'))
        create_offered_plan(self.store, TariffPlan('hot-plan', 'hot-offering', 'Hot', (TariffComponentDefinition('drainage', 'Drainage', ChargeKind.METERED, 'м³', 'total'),), (TariffMeasurementRole('total', 'Total', 'м³'),)))
        self.meters.create_stream(MeasurementStream('second-stream', h, (MeasurementChannel('main', 'main', 'м³'),)))
        binding = MeasurementBinding('prepared', 'drainage', 'total', '2026-02',
                                     (MeterCapability('stream', 'main', 'м³'),
                                      MeterCapability('second-stream', 'main', 'м³')), 'SUM')
        setup = OfferedService(h, 'hot_water', 'hot-offering', 'hot-plan', account.account_id, '2026-02', 'Hot', (binding,))
        service = create_offered_service(self.store, setup)
        self.assertEqual(tuple(self.conn.execute('SELECT account_id,plan_id,origin FROM utility_assignment_metadata WHERE service_id=?', (service.service_id,)).fetchone()), (account.account_id, 'hot-plan', 'explicit'))
        workflow = build_desktop_workflow(self.store.connection_factory)
        context = workflow.select_household(h)
        sources = self.rows('utility_source_terms')
        preview = workflow.preview_account_replacement(context, service, '2026-02', NewPaymentAccount('Replacement', provider, '002'))
        replacement = workflow.confirm_account_replacement(preview)
        resolved = workflow.resolve_service(service.service_id, '2026-02')
        self.assertNotEqual(account.account_id, resolved.assignment.account_id)
        self.assertEqual((service.revision + 1, 'hot-plan'), (replacement.revision, resolved.assignment.plan_id))
        self.assertEqual(sources, self.rows('utility_source_terms'))
        assert resolved.measurement_bindings is not None
        self.assertEqual(('SUM', {'stream', 'second-stream'}),
                         (resolved.measurement_bindings[0].operation,
                          {source.stream_id for source in resolved.measurement_bindings[0].sources}))
        self.assertEqual((account.account_id,), workflow.displaced_account_ids(context, service.service_id))
        revised_metadata = self.conn.execute(
            'SELECT offering_id,account_id,plan_id,origin FROM utility_assignment_metadata WHERE service_id=?',
            (service.service_id,),
        ).fetchone()
        self.assertEqual(('hot-offering', resolved.assignment.account_id, 'hot-plan', 'explicit'), tuple(revised_metadata))

        before = self.snapshot()
        db_households.initialize(self.conn)
        self.assertEqual(self.snapshot(), before)
        self.assertEqual(list(self.conn.execute('PRAGMA foreign_key_check')), [])

    def test_repeated_initializer_does_not_reconstruct_missing_projection_rows(self):
        _, _, _, _, service = self.fixture()
        self.conn.execute("UPDATE household_services SET preset_key='unknown' WHERE service_id=?", (service.service_id,))
        self.conn.execute('DELETE FROM utility_source_terms')
        self.conn.execute('DELETE FROM utility_measurement_bindings')
        self.conn.execute('DELETE FROM utility_activity_metadata')
        self.conn.execute('DELETE FROM utility_assignment_metadata')
        self.conn.execute('DELETE FROM utility_agreements')
        self.conn.commit()
        before = self.snapshot()
        db_households.initialize(self.conn)
        self.assertEqual(self.snapshot(), before)
        self.assertIsNone(self.conn.execute('SELECT connection_id FROM utility_agreements').fetchone())

    def test_availability_extension_upgrades_only_wholly_absent_state(self):
        before = tuple(self.conn.execute('SELECT * FROM utility_configuration_schema_versions'))
        for table in reversed(configuration.AVAILABILITY_TABLES):
            self.conn.execute(f'DROP TABLE {table}')
        self.conn.commit()
        db_households.initialize(self.conn)
        self.assertEqual(before, tuple(self.conn.execute('SELECT * FROM utility_configuration_schema_versions')))
        for table in configuration.AVAILABILITY_TABLES:
            self.assertEqual((), tuple(self.conn.execute(f'SELECT * FROM {table}')))
        self.conn.execute('DROP TABLE utility_provider_service_cutoffs')
        self.conn.commit()
        with self.assertRaisesRegex(HouseholdError, 'Incomplete provider availability'):
            db_households.initialize(self.conn)
        self.assertIsNone(self.conn.execute(
            "SELECT 1 FROM sqlite_master WHERE name='utility_provider_service_cutoffs'",
        ).fetchone())

    def test_schema_version_and_partial_population_rejected(self):
        self.conn.execute('DROP TABLE utility_compatibility_issues')
        self.conn.commit()
        before = self.snapshot()
        with self.assertRaises(HouseholdError):
            db_households.initialize(self.conn)
        self.assertEqual(self.snapshot(), before)

    def test_templates_are_not_global_type_duplicates(self):
        self.assertEqual({row[0] for row in self.conn.execute('SELECT service_type_id FROM utility_service_types')}, {'electricity', 'gas', 'cold_water', 'waste'})
        self.assertEqual({p.key for p in BUILT_IN_PRESETS.all()}, {'electricity', 'gas', 'gas_dist', 'water', 'garbage'})

    def test_restart_preserves_resolved_unassigned_legacy_plans(self):
        provider = self.store.create_supplier('Provider').supplier_id
        mapped = self.store.create_plan('water', 'Mapped', provider)
        copied = self.store.copy_plan(mapped.plan_id, 'Copy', mapped.revision)
        supplierless = self.store.create_plan('water', 'No provider')
        unresolved = self.store.create_plan('water', 'Unresolved', provider)
        self.conn.execute('UPDATE utility_plan_metadata SET service_type_id=NULL, offering_id=NULL WHERE plan_id=?', (unresolved.plan_id,))
        self.conn.commit()
        db_households.initialize(self.conn)
        issues = self.rows('utility_compatibility_issues')
        for plan in (mapped, copied, supplierless):
            self.assertNotIn(('plan', plan.plan_id, 'unresolved-service-type'), issues)
            self.assertEqual('cold_water', self.conn.execute('SELECT service_type_id FROM utility_plan_metadata WHERE plan_id=?', (plan.plan_id,)).fetchone()[0])
        self.assertNotIn(('plan', unresolved.plan_id, 'unresolved-service-type'), issues)
        self.assertIn(('plan', supplierless.plan_id, 'unknown-provider'), issues)
        before = self.snapshot()
        db_households.initialize(self.conn)
        self.assertEqual(before, self.snapshot())

    def test_restart_does_not_mask_unknown_assignment_candidate(self):
        _, _, _, plan, service = self.fixture()
        self.conn.execute("UPDATE household_services SET preset_key='unknown' WHERE service_id=?", (service.service_id,))
        self.conn.commit()
        db_households.initialize(self.conn)
        self.assertNotIn(('plan', plan.plan_id, 'unresolved-service-type'), self.rows('utility_compatibility_issues'))
        self.assertEqual('cold_water', self.conn.execute('SELECT service_type_id FROM utility_plan_metadata WHERE plan_id=?', (plan.plan_id,)).fetchone()[0])

    def test_restart_does_not_mask_conflicting_assignment_candidates(self):
        h, _, account, plan, _ = self.fixture()
        second = create_preset_service(self.store, h, 'water', 'Second', '2026-01', account.account_id, plan.plan_id,
            bindings=(('supply', 'stream', 'main'), ('drainage', 'stream', 'main')))
        self.conn.execute("UPDATE household_services SET preset_key='gas' WHERE service_id=?", (second.service_id,))
        self.conn.commit()
        db_households.initialize(self.conn)
        self.assertNotIn(('plan', plan.plan_id, 'unresolved-service-type'), self.rows('utility_compatibility_issues'))
        self.assertEqual('cold_water', self.conn.execute('SELECT service_type_id FROM utility_plan_metadata WHERE plan_id=?', (plan.plan_id,)).fetchone()[0])


class PreExtensionCompletedMigrationTests(unittest.TestCase):
    def test_original_completed_result_survives_extension_initialization(self):
        conn = sqlite3.connect(':memory:')
        self.addCleanup(conn.close)
        conn.executescript(zlib.decompress(base64.b85decode(_PRE_EXTENSION_COMPLETED)).decode())
        before = tuple(conn.iterdump())
        with self.assertRaisesRegex(HouseholdError, 'regeneration required'):
            db_households.initialize(conn)
        self.assertEqual(tuple(conn.iterdump()), before)


# Synthetic completed database generated with the unmodified pre-extension
# core/household_migration.py and adapters/household_migration.py from commit
# 6013431. The original reconciliation, archives, frozen source guards, financial
# facts and identities are retained verbatim. This fixture never invokes the new
# family registry or apply implementation to establish the expected old result.
_PRE_EXTENSION_COMPLETED = (
    'c-rlKX^$L7cHnpYibQ{@ZcKG=MBd3U1yEFp<_-^;$I1gqXhdd4k~ONX?y0JlL~8|j1OxuEfEM<8KJ8%x`vc@TtXa)y4EPr`|IxmP'
    'ydpCr@~W)rVzW4-COb1C@?G(+coFg5<lg;9+OsEj9zDHt_u2i&kAC{j-6xYf&nDWlJMTT1Xe0>EFXyXMpUlWSpr<7K#pQB!M&Z$d'
    'eohxlGFxhg?`Xmwp~*DV?mv1qxi@*DefZ@5!#huYuKjHC^FnL(=gH)Q$&<;WyOXCi-&-C|!z1nSBkldkg9*U*Wb*Xcllym{jSIsq'
    'C|RD*wP%yRex^No4F5fU@SxZtfF>&%o|09u6^#4Ao#zjpX?LGL0brh;KD+-AK5^&ahgtWdpT2Yd(bLJ3XAG;y+CdxQ9BBXL&V%QZ'
    'r-vBf@#u0Mo{z>O9qINlg8v&DGH)U47P3c2ttnq7xSYyGtkcmxqp#|Sb3qr=^RPr1fj#m2<zf7HGdsu``)b`6cZ6XgpU`;pf-F-u'
    'VIBT;Y@A>Oe*-MxbR}{SYY5*$`YmLP`h5)-z6OFY9$6<A`&dZ*%D0-N<$}Dbot)|W{xdTfVTY$<g$6}x$B(H%SY0nLv5v4eYVKW-'
    'X?Pj}`FW$_yXE=i0%TSIO8S0D7oShz?-aLUqvwzA|JC!!VPUMXr0Y>zo(ilSkLZjBtHm^!u3i<Uk8XJ<Fljly!eg;{>(A(Hb}oGK'
    'f)+l3b##KNpGcdw$AT%F%lYM!hQ~>x>^m;|j&p)g{sat0@=^Aq!&f9qMvs+DHV1Hu4r{2G1!d_^SvV(Wu?#g&g8Ai{PZxDkd3h0L'
    '8X=wY{k1_(g_68Xj&Y{q(XsAn*u4e+xA3TWq?nfX)*In8oGux+dynx2kZA$EKUxcpRJb3mF-k>(;|J>T3c?k<B#RgHbT*ySin)^L'
    '#IaNa8<Z;>{B$}G>6e+lR@kHSvy1aNZC2N->1sx6EnAG%XYkdMQos9`le<6D4#fuGgddL1C@_?fO&dkiFXMmw@{-I~TxA`VrpbJ&'
    'GMOM!g{J8k5)HjbwZ8(1W+O741JIw7+39jc7AwgovIcZ6GbDn>ILs_W&eXBMx)KFGc>H8?|K1~2&!akTCZ_#T+E1{ockevCd*}U$'
    'Qpt#-n@<P1%^8ELpHE-BWb@<df4%<o>%WJ8WGrWDfV-G_tnp36|5hsdPG1J~9}=eYuKvf>@2`G*{ol%8)(8ADSB}iAEn~%U^)FZd'
    'e)Z?8f4lm_)o-r8yZRBn|LumqpQu&<g8gGL^)FY`^Erd%p8=BZIXu66{p+hg!lP`0!P`Im$8Q-MhJz(h(E!Nu^5SB~Kk^Uk<M1B<'
    '@%mS<zq$JE_1|xUED0z~6c%JUPk568^BbVX?|?tQho8US8ZbJei@yvO(~Fcr|NZJ;0h}L!I)4Pp0CnJDq6|mF@+LEVz@4-6`RZlN'
    'p8p9m^H;CG1*ZIX^_|ua4w-pN<ZRl?#<lbN6YZojU_xvn8yD2|G>T5M_U$4%P~?}j7DJ}bMVOA7lxa>V3D?Z=$U!HzJ?h-q8I3*W'
    '2fK`03LY&#n_ehGXa2H#+$;>egE6xd@p5=l%vqW0EQE+_k3e}aZ*L2pLCU)}lr2Q95<}IlE8|7c%C_u>CH*99+pu0zvQ8Wm?DPz5'
    'ahe-g9;Q@({^9#~@{t?oP(WtE<%~@diO1<rXEW&wmJgAoI#y(Lxvc8a#Es8hYlmp8;jyNdUG=&=ON0B{q%E6$zcd{((rt8t^WSle'
    '(Nz0&Bhxr>>@-!tlOU+aKxyoY4Rm7hM2CUdSn-H@*Adf57(4EXW3hj@C?Bo|fN4;SF_;S{Pxz#NW2vQoc@9zU%kvp%<}6>5<~<V0'
    '68T+{q(flYnb7{|FWw!Ej>f{M)0)}HUA5`_#c9@jc_{W2M3TFrQ@S`U!xpFOq@$MmEDt542;Y!J$6(n$pDw}At4^iVaG``0S<82C'
    'YY1qNBoal0#=>{Yysa`KXLIu8xHw6$LyVC4Cc+Lfz0mf9KzHFs5JqNTno%n8#elBQcLm{U`OVx>?f1Q9r*AF$e<z#O?LU@AYJI*~'
    '$vU<DZn<Nxuje|a-AB_<uuf^Lrk}Gk&EZf}KC>j{Va6JbBFer;PkHPk%TOK8=={a%<zcDm(QQY&^XUD`2=^X5eoq^HjE=oeOFxeD'
    'e~x%p7WAza<$*z~nn&7ulV=}ICXcicLI}srM;`pC?P-s7v1i&3>mxxYar#n)9Y4(8GBb|Bg!flh@5qdML3ibR8JDR$E_knsUPq!F'
    '<ZUvyN!6`R&|~4t1-)6YN6E;?vXvN*SxK~^50=+tHvF;W);^S~&@Ften4@RkLL2*5sw_)rsT85K$Rq*?YTc+hS4q?YMW;t}PpW~p'
    '=$ggv6SwT0{=s<OS2@#jAjb*XiWx7~$25&l!`r&TmC@Ps#e%T>+_CE#*t8?v3r*|>hT&2_GEhjuzziu34eV2FqQJ0R&$2?|pwMs$'
    'B_2Vp7dSd;WiCseONWvfDOuJOoQ?)pDP0-Q-yXv&Up(60G;4?&vUxFXGY?hsFAax!geH=5AYrcAmK9i$XE-kQA`e*>^^rj>9fuKd'
    'tk7}wz}KnonbfrPP&WfVBCZ~}*mq4I=2f4$wr0UoYuv6wkE~T*C1AE(PG8Iu&9e8?H{++PEHsRIHeE7L`&6047$SRdF(dO@mgekZ'
    'O_zsBhnpERT$g^#XWC#vi7lvw!uvQzXKXxfo#NR5eBKVhC#!p_B(VgzTBWH5hRNFrn3f6}ElaR0w+4rIy>Jwx*b-5amqmzL<N=2U'
    '%i9UCs!@2YK&Q<&2vIRs7nzs55x^0Wnp=U!YYUCSdrMYGr}K-;djD;#N!+a(Kkc11^@H`r6H2=uyH0}jFMOlUJePYajC8u>UEf#D'
    ';{sJXaXFVU$uuq1Ze?{J^}J2WNH@URni|s75zkt@dz&p=)e1vx0ck_=Xie>CR;46Xj<&59Emn%kszVh)y{rnfuJW_Ju#4rNyCUhO'
    'nzCMkzPZxS&4W8=J?Tck-C%LwHh|x31?{GQ-dfr1MiAIyt?nk_-%f$=CNUVgD!ATXxLBNjPUmcc=0==`3-W4qPQp{Rsv=Db#rC|^'
    '>|N$PB+u6N7k9^Q=CmHz8hv$;SNxsQ+4RNKpV5O`5t%LN_#il6ELghie1352s{>a4$C83)=OHvXNT$HSm{o+$=XAC_xb^W@2jH;5'
    'OKz0m)$--}7pKgJ%Esj08?^Z35}7z;KP{X6G#zLjx8&~(!dvM49s7xVhd(#?Ps)Fq2ValVPl91>{-DXbS^OvexEb{O?5B)6X#qG#'
    'JfXsAkpQLNz#l7+jyZ~P_dGKhEzZxNQJ!9hc02%L4^OboKi-CnoH#|WVj>m(y)H=RiJ@0PswFgUo_tZPJij%+oXy4u7c9dIQ{Z$#'
    'NeB`r3RVns@@>{U7l4$=;!F6BIR3}*yJXN(&jVhpSP`v^2Nr+(>DS@}Nd^z;icDv0w!~#Irvmv|lk8J$NNBH~Q^~YsDf@U(=zg%A'
    'lM9e=HUPbtE_tVzX1~0g2A=`JF3uOL(*P6<{c;t9k?o;|{=)P>;B;Qn^c9;sdHHOmt+0ZS4oSbfn6cN%O#3<`?P=Xd3*?v2nUw!2'
    'ZUd_f8J}gdq!x^!6p2)<7UYZ5c(XTSVQd3Z4NTc=<t532l*A8NeKLcaOv}IWBI;~<@oMROIyZ5imuVl|!T{JAnNK6SWH^5HNw%N$'
    '6UNKzS1@SsAp2D`IiDPiKRFOhA#d1Z$at@0@4Fybyl;7M$@0`E3ErQ?46Jqo{wsk`!lB^-7YA+$bk?OF;N>QOU3LR>*$5;Lc{T!R'
    'K5~0-lRkAY7i(XKhg>p#OZdw@>#*RF!tlW7!?uJu=>YcmlY`)L1>Wr<UXkT*lbkglke*$vUL{9hoK}G5Z;SY3>L?7szAf{w_rsVS'
    '(ZE~ZKV!C)hTz?wWs@-b#wQ1Is^$P@15MbYbQDH_tiB`d6am1;i_3XTQLe101o?IxOIE29s^po~GjajX;1TA7apTK-==^uEfegu<'
    'J+VUr?^cUT+MArof<Nz2UX_g-WKM}(!Dmque=Uh?L^&1gn!;Sv)kVkz_k+vT<$`Ke10o@;%X=hQw5<?Rv??V+77UJ@h=nF{0v63y'
    'PvR8~nS^jgtk;%Fqb-naDJR*oo?Od%QZ3gd(^5?$GoGYEx^P>R%I#~FT!QUY(oAThB%El&`%_P}>Jk!q2(_4?aTZ}P0>;L==L8ix'
    'D`+RS=u5eD3>Dq17$%<U<zKR6Sxl0r{E?Hi$+MAL5zpKYDG^t2P~@Z)8ptUtx;Q-vD>^;NSHkHF%4C!oeb@0=OiP`>!v>{ZM2T$@'
    '*LHjqc!6P=F17>DrP#zIvVF&M3}i$u4xG@y5NLAPRuEsGrN-VT;5@Kpz~FoyO&4d3tC>KjS-VzFz)P4(=V0&Hnq-`KSl6%Osg6_5'
    'Cg!xJf^ZfO4WQ63c)RlpI%hcr9wsNia<JHk5Mo*D*u9ED7oUEe5hUX_|LwSHy*p4UHcn?C?AJva`Xzi4XriD`6>a$U>^L_k9gsDz'
    '9oafLh~a9*a&hh@YX$IH|C;A{&VP|-x$AOQ#k1Jp_2igkVJc~v#;jf;UlY<yNv7GQNXQZKJd%O<Pbbee8Lsfwy`@!?V;WCyY5!GI'
    'C9JeK<&@@wrFptGxx7;aT?z@a_{+Wk1<6ulrim&jvAo=Yu<ik@N!E2(@`>}Uxb$;y3wO_L#acMYfzRj*61-yHP5ShdhuFArcuJBW'
    '@Sh38ip<U>QWA%}gNTKKx##|D`XUZFK^aV!Wzf1XKOpPFxMW%D^F_#rh=vfHgt6(6U&~p2I^{7vOTuO{^z~?at8rPe#d<4od_lLk'
    '4%e_e6(@pYt|snpz7&)W*L5K%KJ%fv6ch+b3G<&(te^ymKwL=~k-%$|bJ;*^tsT`b0`*$QsV?1QOxVc6O(H3ci#B<?H5P30K}uw5'
    'T$hL!R7!R(k&A3$B5l-tVM4%ezbLU^l-Msy>=z~WixT@qiT$F)eo<n-D6wCZ*e^=#7bW(K68lAo{i4KvQQ{^qO5|yfN&@;}aX}(Y'
    'wKU|aifNi^;#oKI6kd{j#X_1_7t*|9g4ff;6ka)9YnoYdx{`2eN=Th55HI8%bpaGzK)}%i48-K5F8qu(v-}`ru(~ciG;&?N>=4Vt'
    '>G_<ec}wdKsW7Nk9k$1O$*M#m$?XLrUyUd&E0}{zM{$k8+}SmT<wke<Fm>0w@5T^Uf=Y$*0WXd>n)lQspNfCsf!GlHSDX{ivR$vT'
    'ZlPmgNg|eYyDT#WxepW37-E}Cf@=4zEX9ssgRB#)?_L!?*7i54fW)>~=UA@0#t}zi^*d4$YS!)qX(QTFhBU3F#NR5|Xnu%%zLL^^'
    '9c3x3p`iU5%6<)HzlO43L)ovP?AK8CYbg6Ql>HjYehp>6hO%En*{`AO*HHFrDEl>(o4JOvlx5QI71mGUbV|G39BFE1y|VpVTAU!t'
    'ljF;S_9?9DvdBSQvPwH#C(n7bsTGoCztxc%e(u7Cj9Vq1_S=FX;d%f47v-H7c*DX{Trk1AyI_)>$GCx2lMeeb#1J4~=SYu#?6W`P'
    '#5LXOG6xcP=~TEYF8=v73peZS$oNW*bGAgoPB7-58Ghf!7FILT8QZv|kv1HBU8CLR4R)1mr7D15G&{(WLxx?l?x6429ro)E`*nx?'
    'y2F0mVZZLMUw7EAJM7mT_UjJ&b%*`B!+zaizwWSKci68x+|YH0G!G(6)>o1-?G_)hER7^b9p~|I`S=yXxTW#DnpUb*ZCqR!cJ-k{'
    '`f+nB4q0ld$Ff5mJ2$rQpk}I!gMBtuG_5n#LLjax=o=7%;!1+Pqbmvd#X{G+`9d$#Qan#-jV&0l$2P<s3~ZiY$;nYwz-d`H64?{C'
    '898lsW{hhwOI^=Fa5GMHy*+N?UL;dkRI`L9RyW+lRVC4bUjN81-95oo)KIP(5~RWnp6<2ZGIJ}AB^p<l(pGCMFQr4Qxo4)mM(VY5'
    '<^a30bI2U`#Ie?2%F4*N-#@co$J(!B?bosP>sb4Bto=IHejRJSj<sLM+OK2n*Rl5NSo?LX{W{iu9qT5qW2H%u%Bsglr4z_p)MXtj'
    'P0<Xyi>8#ds?TYiDo|>by(N|0GfGP5H?nk<rJ}m7TQ#t6w>HeA!1miRQ)cgQ`(=zFgrc~VWprK2y8C2u=h;MicIUkZ6Ro_IwbTwp'
    '-J?C5{Pi>K(PQ}U`GW`AlgS5@CzD5aCr>rbIYyj3Sy1SCG}gE?SQ_E(Urz4+>~KcsFIF!Pd4r?dj&|qK`$_A24<5g#jXp-l-lwG>'
    '$N4`;yaV%yR*QI$F&>*o+Iy2{A5A8Yv=OK<95)(y@JG_#9_wQJv^Ca80C?`#6rmr#qa}ZGAEnenOZ+G`;c_Cerpv>m!;vsJI7Bbz'
    'XWUV2B4N30O3lg`-3ePBq63X9U2Dmm`<E4B#%~e<W~;B0dy^*;e(*_E=}lg75K?Bbg%I9mtVz~0^0(Qj=>QVfH2#)sK9n0T4<+3N'
    'Zr8iO!+j^$dkGC<gPZ(PR+Lhit2Da*NIM+m1CPd|c+k<2@L{&9BW0iV{^Wx@&mTO~P%?hj^4;4S0>Sw3$^D0Sp8Q<<+2rR1-7=1a'
    'Dxap%_JhYyCim|>s<stc$){nO)l+t>8C;;WeDI7ps%|-*lpl#FwnB$+d%u)*Xfbk*<hY_p6!>J#l=K?s3&HV7P305IHH#*M5Con|'
    '*2>^%IX_w$sPG(*M_2!J^~bB<U;Xg<o7aDP^@pn;uD*jtlVhCz<m!e081WnV*kJ4)Klodm3~1AcXP1GEN^5K>!uhXxXYmHHtA7CW'
    'e)Ia*SKn)|e|7bz*S`jgzj^&Fw0g*~eOSUaKJXV_@Kb{G>AnqAmjyJJIf}~?dhy|<SO0kR9iVl1^)FZde)Z?8e`AQklOL~seEsba'
    'w7bU<EMUj?<0ntH&B$~E@u<A6C*Ya>UO+bAc${JU&w%gu9P8f!YyWt}@hqYmSN}0avZBFlGBT-f8WmR2QY6z~@@{!S6v!$d1pocO'
    '+4$YnAK~>!oQofo#gxZ{3_CX#(=szvE^wBh^TCs5#R>y@!%C-8%RgInfpRw?jl?UxlTr$`v#K<sg3d0$uwip5wM!X(;~b$QDT&jp'
    'io8pW{8qTzNtET*hNsHd+e$Vpd%0zZLh?!l4|}z7XkvxT7o6blG+hS&WErN-e?C<qaZWv_MEZQYP^5``H5>|6l&@naC8iMxR-lf='
    '_3bt>X5M~r3Bjh=U6_b!B`1yI+eFBc>eXrh5WD^IrrIGIV=<2C5Dm2SshgEqV)GjMs>Mmp#$2S*>I7!1)^>f-^}&%jmDdWx^18pD'
    'IAhlcM510$8_kmYD%;a5!X)nNNEK?Fim<k!dp_`bRQE;$e2r(li$gZDjTH`WieX72c}4tcIxTs3@mcxBiV5;c-YI$4&N&r<8jGNe'
    'vu}^ZkBzg@K`fp>y8l<tCx?pnZFt2ivSnPlTuo=7VKdhj9({bUq`$nRY++{n@y7?e#(G@1?)=kFKZSNxzZf3MO05n?Yk>%uPNOJy'
    'UnDS2=L|$#0gNZ0OC8JU66naC*@I690h4bUsDW^tQB>GNAcZ?0NeOaskS&o}?@MOz(YHZleJ~<3fQKY;>&ceh<kM!NrERyweYZXL'
    '^ZSUB+No`D-(7?IRe-OF`^%P`Uv7)*Mi;KL10CZFiMGIRV=aE?pk5cJ<Bg>)*&R3D63@*}JWn^s77i`k0{_kR_%8)}NLfgas5}j6'
    'L@sAt$Sv>M<i+P@F`HsbYw?atL|X}W(sWCr?IF}&xD(K}YQ;E!1-Z6B7Td~o1>)ieTjG9PYSf1Lamy|7-fGYJe2XaG+Pww7TWe^u'
    '613M68`#~6o9!;&0(tEL$SdrIzXk$3eWX{|<h}(WJA=q@VPpPqgieY|lu9f9l0-)c{di_eY`YDR>{^goI0e}-+kn;?23lu3(7MAw'
    '>uv>FtPcV$8)iLdlPo{mBG5v3$MQ_#IMo_ehpaMw2O%Fz^N?e-Qz+wYpo|AWxj(j23<pB)nz)%|=Qb|9SwaeJpNpy-<k}p}2EH!t'
    'Ew{qC<u!3_xe1OfuaR3xhHM)wOR^;cnTh<grB)cL(m=^*)A_~aY7q1WO$POoQF+#L2tiFoz8+~!QXU%@)g(+pJAx+OESh*n(9}1J'
    'roR1|C{NL?Jq?p#*Fz`WNRsSS>ayye_s9>;IgV@`Mvi4r-8MZGgrVyg1e@4%EiW()&ox8Sj||I-kcDXEL@0Dj8qpxM-M|f^gYBTB'
    'w?qepJ_$Tz*daEfAk+=tK%Qk2-!qA01-4^`ffaZ*!z&CU;$efh0Wqjg0}MEA2^}oUv`Y~J&d^8?X&4!fWtyHHxG1EiZ6lAGZb)5I'
    '_jQ7a?htI-w&6v#0ZmP0B5D{8*&0G^1&&%e^#Y$D>{%c|1X;EXj0t?*pq>GfCbBIDaElz<0wHv5-*ik8QJq=_j&x%ngnTk%o2*Ys'
    '_>0Tssxz~S-30V(%L=T>GaMItk%ugc`p5vBVU~dahK{QPrWC{xc&LZE8Tb)#^~lA(Yx<x_t^+;X9zEAJuxUrS7n;}&48x_M98gHY'
    'zziu34eV2FqQJ0R&$2?|pwMs$B_2Vp7dZO5;+R;L<!9524w^4*F0u&|%K{~C06qq_J;RP*!i3bJ7PZY#w{?S9k>mJ!82T8wj%7y_'
    'M>Z%6Cb0fC@Q{d|1QU-0df<Szc5M?m4)R<lFfk|u-3d{oQv$l%cKrxB223O0BiQjw<XhPH*txORRxoMB6F=}#5QQE>y5|@nC9WTW'
    '4);RCk8ElX+b1E+D<34#@jOeneK!nj>IS9@b{L~!Ro&@=vR%kz)<@?RI=>0ZuOGIG{yV8J+F&T3a4OsenR$)HzpQvyR{SfgtIkSx'
    '<CBq86}V^Q;(}FNOIy`dTaUH$3|r+6{bYxSq@8w%$9i#_cyK-srn4zWOtwdEM%m_d)g}_5L9%tEjjS+wN@Zo;Bcxym4^tn9@XT|-'
    '+}kF|GBOMjIy4Nh32vHYSl|v2oBFyBQvm)ES-RnRy5&X0w1v9xvCdC~PjO6+_Boh_G%kMO6ZznlWy7=i=kV}+@roa`41xZ|`Er^Z'
    'UlN>OygFv10P_Bf9+P=^ykJL4&ySPCk;exSIh)SdDJX5!13x5%^`~J91I~^ksXT}!jNQ)aQEGVDjx66bJRO{Kf?&2p9z;=y0`&|%'
    'v?AAnFbZ3q@98$d6ntDg@*LN**|il(X?OmO%Q-udx&R7d=bCSX0y4z)GU9p_aRexXr{M<RmfJc756^(GN_Q!!y2z)F111bnM12?J'
    '%eBF^2NURH6JiwGz`9pKT;C|-75mkb-w<Yj%EN|>4bSwQAYcIr*a8QPwhrND80rzCj;>oS^?Z}i$PeKM(uoE0#0j>{?=)1AU~87K'
    'HLKW0Aj6SIfQ1+we1~ZT!!^OL^ufvZy%0ylAOXQ1M5nG{fJQMQ2YbW;Jwj<<RIoMMV%vn73?sXYkzK`znJ{q10*t9+*w`k9i6XG%'
    'Br*cs@k5;$QKU18HW2jydum~aI845M(1CgdBeW6ziJ2w|rfwNiSAwZ&faB#57iOOud4NyIoDr-;q-{~`Se9!M>RVLzV7eM$#x3F#'
    'n}EZ~%s8%K>TVKK;i`gu`p5-G(((cefd+O72CM_**-k)oWWqlU1bWvojWCK#=E#^<;A1d|)YL(c{m|Uf#FRR2eRUCtE4bLMjxh24'
    'Ab<&ptk4d0utyF;fU607)@_Ut1-dvO*_Lev4n-gW!1V2-EW^|&V`@l@O+<Y_AhH2rn}GEM&(pJfgXlN_Lu7=y?gI88-QcK#GB&|q'
    '3BXAS2q8h}S`|!<4Pq)o(kdfqRgq){Gl*QBcwj}q3!?-F;7<_~0*5HnEt9%7s8|O)3L9K=touyf!THuH4s0u`AZfKl@(iF2$%=@$'
    '2%$polAe*&;q5D|o=Jc+-~teE6aonQsLhy)JqRo;3W~@x+{m{bgSbEih&!ka&#7%u1m2~yhT^Tq?u*5A1;Pn@rV`9h88al|TNIka'
    '0b`F1-LPy5oCAAkP;d+oFbq6vH;g=RkswHhR)D+#A+QOmIk3R<w)$hH6vX)W%<Rsje)0%@J_bdiTc9z`$Oc;yf+7X`$=n{WqL{iS'
    'L<pfrbj$L=O@Oe0L<obIpac87jp3EuztRsc8n7fkSa-{aKwU&3wgDT^AQ1+K9HJlym>{lqA&3e65P4P<!R#^uD+I9(+>P-oKD}`@'
    '{hX}Um}e3Apw#jV9j02~MIKBx10oZjf|4-80BnU1o~!N!u1`Qf!8Iiqfm7u;c4RuXv2pCOLzMes2$4o;dXDXRA(*@%G<`7Ti0Tw3'
    'R0!G<L;MQfO<?Mw=Qud@Ao2ophpk9AJs)|S#IR<{wLvX}=v<F{2pJtS1U2FN76Mtt5e{@h{K#^!OY{J|QXl4H;2Mr+W0NA_q!R_y'
    '-Y{yV3*!1sKg$74;YYe{g)omzCVD0Wih&Qa%wvmh9`Rhzq^4&=u;_+i1UeG2h&d#B7}1U5SUoePA0x4WY#*Ey*9UtCey0a&6xe4Q'
    'P6TeKPhA57<B%|Wu6q<3fsMl;&<?l&4j9KxBAFb~oSd25Gcu$wwXD$80|;-iK|{wfed3uo)I&YMx}!&iM-U3ZDFY5h7C2;j<k-}w'
    'k!uDh+5&=oBMHw0CpiSo;<|?IvBhDZr8hkcVSa$X2XhHBL+mgwn(7W%55h8RQG^Y{3eZLcR5*m8pI`<6CQKza0xwyIpds=t7TFtK'
    'sQVb~f(=tFa7YMoK6bz}GjwnP9Pq=;2!zz$DBqIPe%I8Yj;`B21t&U)*dk?QMc{x1gnEGo8inXSLavJ<2fP`>3rqys)Noj|7(&G4'
    'OEPi;VwfJo%u~?4jf9DG(+oj_+OCPgRxrQBF<BzcVzY~c*nl7bqG6b$p+`etui=7?2j9)|9d}qyIzPpAkTAgnm(oVQ58kouQ5ymu'
    '8tK$zNkkfftETJ3u{^MO2KX_SZX(->bl(oaauV>o$tJm%o|CkuZ2<j_z^ePE1#V>o4vP=K8^{3P(*?}~hJk>Fv|Z$Y{sG4Zi~_~T'
    'CML{BhzK|8e<n9Y^u&xp?1n=#a6FiLo@ao|1u=q&O_S=NPe=%n1jGpu&j9PLrz7H{&>(>x>5ji)=9Lc_?ujFcP{j0v5rV_%LKq9)'
    'j0K@MpyaxMHz*m`@IA+O92YFTi%lm2W$U?M2NAe-+rY86ad1QAU?1XD(++H(xVjFiCbWnR2*F%r@38KNPGlNj_dUxp4a*HN^1(=i'
    'm~2S1yvZTD46*t7;*89ue*+!aHJY@qB!&>IMmhnBivk2<XnHilJ_XBXyB-N59D>GR30?v!)x!{_gQ^U{B!a6Qn9-I}*~xCDp3#C1'
    'F^{j?;F)mWizUPY-?zcShqeKsgl=QN+69D7z|n_b&&3!d6*&l0X^8qK#X2Eb*}LD<_l$fWB0n9w7BvjEm}oiF0e$1@5g0&-^1vP-'
    'WK!P(&O+p1`i>q#m|=s~#g-)Jg4fnAHQAO{HUWXW*<i6DHm3+;91<~GXF>c*9K&^WR{P?+4opaRX%iRz2j&2R1~0;d4m|Y|CnZ}o'
    'm-4BCmM(QOA?yK1Qa3#6BHz|AiXi9-SSS>L_5{7@xx{m*P6<oWLTDRcmxb=waR{-tH2W$$jb&`Cs8B4?p*F$9Fu{!b2!qmb>`?a%'
    '%hy9tGlqrj0Kz}Z3T*<q(`5B75I5<L8(5a*+7R$o5cW2SaD16}UtHY?>>flxfd|tH{vCu7L<o*)xxj7{Q`>`i?jht@1OkeP8pLrt'
    '({RA&wg|+9{c&x;ONNqH#>lH8<cFchls|+)h65Il#SWeoVQPAOMIK@w*V0*`t*!%}ERcYf9v}#jl&_;LNo)DAiN1@xKGhL65CzNN'
    'M8pqlYGVWZY#lox4c$l&0Bg^nENsvT0)wdoWlS1aKqg5V%~oLhsd)MISNYmBt5?ZyM#xvKO9zgL$3gN7pqh_*sob>7RBT~T$=w;{'
    'Yske8jAK$z^V6{g0y7`51&C?m8t|4wg0^f6*0L6)bj#InaHS)*11@f@gs^xi^l)%i#%%#@sgDxo^o)psKrI}bQV(I=luhzN>0ovx'
    'nU`JmCAo;2O|#_S2q9_56+?VIbo#aKc(FU9p=IIf>6m`$$Olz=rNAVe^XsNLf?^pab3>ErLB7dHa?x~4`lni)VO_W~lqpNhBBAtH'
    'OBSOMersFtF3_|*u=~f8%cxiYQa$N0zo)6HKC{EHnY$?4VlTN1RHB6Iu0kpcTJ`#9&dv(ST;|m#XFP3=RJoomkV#PAG7<@|W#kc+'
    'e-F}#=Ac3rgK3jx{CaalSyl<MR1;&VCd9Ho5tecSm~8rpn|wD)htwjKiIG_<1x2#=3bN#ut{-i3+gBkFJ72AK>csb)u1}uqD7G$B'
    'C+j4oO#ZeHU6S5Xs#pw$^z<;B$xwdQmBZf&r!s9$q*9AqAX#RnWdtkT{HeGWv=6y*lV8cqtXW0RAWD+!%p6v4+s%Y9TmMoU$?Ao>'
    '{k@68Rl6xulS@tK^b2<NXyKAw1{MS3R(ii~c06_d<m+*M-!9`@<q8)rkS%Gz)H}OlWSfYmmnqAzFCmxS3)2N9^BPc6@sh*Q#JYT5'
    'WLL22U$fv>+;GFz&ez;1a!~7v4m~Bm9*uFEtxCy<7w2E>)^!ERwaEirNYHARkw6ORW}`G)+_Z_c^?CXHQ3Po612(?ICy|NrKNml7'
    'Dh((qG^mb%O^49rhkNl8y{Q4NGys{-|6KgUtu`>Rm;NEr2C@-EDlipL=|$`Y)S?hnMC68%Lrf||&7uNw7eBF7-vV85@e@=$+e8Hw'
    'CZL!c6#tMx6?)iq9o<Jd3aoV40yQk%jo2P3_+iL+itJjZSD@9`pkZL8xWJE#pBU8<g!fq1Ajp}|xNlY(*p^!_!?xQE-x}_Ot{}})'
    '?ld)MoKVsRQeiHfY>19^Ps8pl_`enFg&{Ohk|=L;v&kvHqC%#RRBhX6k{!b_x$UGSmPzY23ULSUEFN0d(58fw;}&qTb_b_r13t@k'
    'YJWFyIW3+(R*zVzaT_zTgIJz^em=WAqn(h=`n0jFJAg9}2u}0EylYS`H*I50cLu}aY1)lg7Mr(m3w8+8_|*FrIK~azxJ_HYE?so('
    'aFtn$b~)^mW4tq{bhUTMqlY_%LOb)8{CaP<Ko<|PY-*H4y)zh;)?DlGC^sEfu6fxJoWw&7Yg^>-ezZNIsuY|Jlo+{gaP>NH^_>IP'
    'r~}v7IdIK7aLt_q*Qx{8+BtCTI&kfs1J|ho*V#F6-8yjHodega1J~O<Gl6RD1lm1->kZou8sb{hhIh}l;acN{ch9=vTJwf?&%WVW'
    '1BZ9d!r@vIhj-7$;aVeychAb<S~G`t&(7gmLx*?I(&@F9PTxICr`K9KeQTDkyuDBv7n94?%k#w)+OTr2x(K?|GRI>$s9WDNx@J1>'
    '>YuLuc=h|MA6|d+`fsoPaP`C0cjDWC%!11qSrzjeysW19NZzoND^!4>g6#iX{h7gY_5Ib49I`*$YV%rL02WgTTV+bm#N^dK04BeA'
    '{p+jmwb#G8`qS%Q16RIz{jJ!<pU!3=$>;M~fmqS>%OdIHb~RZ~$>$}H3ef#ufb0hV?9W%f0lG7)|3B^ZH&@>=$$9;E#an!?m-?M@'
    's#pKWq)0ow`j@MJ2i*RR@qpv^<Lhsa2AmD|$_!X4uX<9*_^sxbVuI{C8PG2?oU!7c0k`itJAMa3_s4#0sLp{Vf=glg-&g<o`d6>N'
    'z54B~y2oOw@7f4oxN^L{Nsh_$%9H*|W<3of5YO`}7fEfEl0DMspuIs{lS%m_{P)KJl}9N@U-@_yn!dWj*oX)hk6>Is>#uMc@_L;V'
    ')Bgol^zRE#ez^LF*Wdid_gBAV>{9p)=o*R8el0;kgtRm(MfiV!gZJa>|JIoZ_!^1OeubiBM|u5r#iSIT{OLb_yMt_RzsOOU>lK`1'
    'P4wLxfVGEe<68b&$?G<@tOoB5*_hV1*>6MJNeql)hHpj+S`%X%TCbiM`o>jXYhv`)e(}CfkqnZcraeiF-I0&>>QUyzR|+Xp@{|G%'
    '@m+d|kyM*xCEPnfoc1fu726?{ua*5+pbA7dEWrQ!?xJJv4t3fua95~PDAO#{hh=Jh2h-~J@bmZU(C3=9P5TvfiS(2TJX0F|_p5&e'
    '3jGK&^hc1NZ;HN1C6JU&DgAnh(th1u64a(!t3`_ZPcY5Ddi^cTC5R2RH3)Ofv#FcMR&~)Nw5fV+Zw4W7Jt6ASeG9spmXyPj>LZy6'
    'l2Kx_o-98+tji|FW7K(H<8hH%`bn~8yDc>I?r7-EXqYF4zEw1g?r0dzXgDXHWxL*1F)_PiVm4!fPh8X8DjrsMJggRYm?ue%z_#$P'
    'yW?TEz{5Dvw>v|e?szyY^p$&pw~B__9SyeyJFt6#wkua9e*xgK0I1_8+p6p&Dqn=Qj7r(EnQc%}b`sT=J{&5Q!+F;axgB(3+uH}Q'
    'n+N6%DG$jp&dSxHcz#*6D@bCS?ZITXfXUu6Oil}!oGruTwt&gqE=;OgTuGbZGWhBvOe80h)F!s;+6%f)M<?j|anL*BP>cqwoxs89'
    'h(jS1z{onWt{(@pBM#<{;NXbixhiE+-(y3rOy!E%ZE<5*FQF?MMe^d#3@IoncX)=hV?)QP&!(=T%JNQ%I?P5VSl*&~md*81qD`q~'
    'UAJoRQ!z!d2fIarWq0%o*+|nkact?)L`8hjuHf5TURc{tOhBL$%Pl^^MWz=?pzj0;n#<GFodi@J_rxh=o3M-Oklz^p<E!1*QDb86'
    'dx&8Msj|r2kYaATWZY5uAe($UOkq3>h4Db88`*c?L<);WsHgl&huG9YWWLMgO{Dd5JvuK{G#;$x<_(u+!MOG(vSf@6R`I;a0-am)'
    'p465Mu*tHZH(I*Ow8HBW8*jSG=thxSUzgnarizw!L4%~n_+OA$XB(|ImJm8m3P=yNt<PF)6Z!V_#gf#31eZJ&&;oHWNwHOqqlWWQ'
    'B(++yGtRQr4l#B-K}gc(7#X`D>J1f0wY6C?F+Z`8Z24T5ALyKBWQIi9Co?i<_jiTAxLmFVWV;Oe;<+xz#z`@R4Zz||SMquS4dGiz'
    'zlDtJrNFTKw@UmEsjtT0yoIb=1FoT#g#L6v*{u^~HW2pla8xSZ`Zl>aG-8+Y@Lb9xV|X4Vp3d^K>BYd8J;;)tTZ6chBB@DDZx7%u'
    '0<t}T+lY2IQ>_qfb9m9tE}qXXZdAJBjhFJ&`SH!2bA*exJr3??WH_gHWvNj%9LGmGaZLwBW)xCl>46nFo)=&exX7zTxw&(W^3w#A'
    '%^`W(c)F|+5!WY%L4B8)ZeY1MAR!^1K^@C5NPWFibLVj{S?EH<{2H_kkTJf{Oo@MXHC7#w@<ttrAuiAlik5l{Zw<)tmgJ6jmiIAN'
    '_BB`b@(zt_a^;vBS9Wb!9a{YTxE4!Q{nKV5ruL}8xV5P9_ia$KR7u4u=9^<-a-~~aMoAV*B;G-zRJUM%moEuAZs<Cu{-jFo%-aH~'
    'x_n7kvc5J#m1amVJ6{e!s220C%a_DuX?<5nrR20VG^x6LNhH+<q$;T-jIU8|J^k8Lao2Pi*5gU8n)Rpi`kKft?p%|H)OoCNFAubp'
    't2?ZtmEA}@3_aTv0rw%Mq*%Dt1ss$}{I+G)$)j6wwCfb?{E}?Ib(_%_BzU#CGn2N=Jv#Uij$Qax5RRb(C6@2GSe$=O=Pb8*y%oK&'
    ')Tq{+zxsN|2ryhB?;D5sy5+lX9>Rmw@4jKE4^y|heWa69zmwa}doQvN1XkXsC0tD_FEL!r7oW!ozKvaao?bK`4=LPNE*-v{cRbAc'
    'AB}}?*Fh*r?H`IgVW8l01%keagOuV(tymeuCO=A^zdIJp7d&h-<<KOaBHn1-@28%?cE6fn%_nu|FDpc}vNEh4M&N4Iic+17<T9DA'
    ')>c|*fW`8BUXrc5e>u7PvqRwK*<t+t=r7(KjRYAF;PHxvr({*?`TpdCJI^0H)9yZh0>b(1^x6G~lc&$_Jp3^4`@!QUll%7`F)RvF'
    'I?jO{CukqZ=V4kl(%4<i<O->CCTILVrj|~<z$XZMmK(SPS+;EjcHrv<^$cKVWLu6$&B(DW&$V3JHyx8iRHv4KBi(2x7YW>n2q(+<'
    'nY<KM@0(?3U6JXiR+Ms;ahpaFjiUvL>PZA`M&~b9FAqyik8V5Kok#CiM!5Ij@q60nV|46&TKaLE|8vB<vJ%17qCD^zkIf_Py~(qW'
    'CX+|n2qA>y<|B58ZEa6`tcyL<epnwdVw^Erlqc8)nTDq!%ohGaFcYzL%&9U?AEoJ-gs9`SW?M|*!@}3@KaCat?ZfI9(|5vTfBxwH'
    'Up=2RPPTEInXQ=7>58SYTMP9eqByP~rucBOX{$I=GDP0DQIAN~M`YtLax8=Dw&|fD3|+?{*u<bJyudU(*9=WRGAt`X7NU_8q0liY'
    '2wZ4`wh5wc>Z53X6Xn7F#Y#IzV=j!s;{-cdx8e;hqkhPv&?kY13_HYT6ok6r8_2V4;(I1>K#4kL7+8U4Gb)5(L_BN|Hy{S}X@G$O'
    'U3Di99}9@{(oQwvr7nXY4ZNn29?~!}9LqF4J8)4*P1{CbCESp@rta$m6Wt-$wr#_UYy+B_$VAjI9MTQxVxeb-yURy8K`4K645lL{'
    'gg}i!Fuo2GDaiJTg+xn<M{-Ut)m&DY)A%3{?Qk$t*=YU>Mz61_>uTUym^JW7rYtODaxu9#c~Uh$C_yA^`R;8EK~KT?kSN$Xtr}B5'
    '7dU!$A*eNLG)5gdxAx8L4UOw;Xk2$Q;{x0HxT>i!BXi+gP3@3BXcs}VrpvU07*AwtCZEw)We;jKUCn6uVUoZ3Y&tJ}xa9eW?e0I)'
    '4oAsO8$gzC1rZLa8iCWJUCyT}FKaXs0FIORr;GChG??HJDP1lo4=b`!Dvp={&+QBr@WcuOGAAsJ&IKxo^C_X>xInqODOKcJE*0!W'
    '$qV3HrQz>*hjf}i;<OUq7A~I{4fE-cu%GGH;qs@Gx5IomcL0)F4mPxESFIo}f+g+$X=ai5j#Ktg$wt#M=4>5@HT~0n{B{k5<HRc?'
    'q_72(4O`lIDNc&yqw6CbyDJ59KTjVGNZT|c6K{QF;MeSU+yt3Z0MhM%A_$UQfSUwC+#<)utn7?alD<y&^V1U*YJXg-$|YHWXmNhl'
    'E-AoT9^J->`z9=)F1;I%euCintL5lORG=-I-!6S5hm)7TB>KHk`;L{vh%u{NajVUxz~z2QpR=o#zR!2RaNio+qqT>QHFjZOcA9dZ'
    'fo1x-FmQbGPrso>eOwqcIW)QFs0w{s1e+aZ+-H1=Ld}m*<%EV9u*bL+4O#@3omsrju!3GJ4$KY_UJu@awkt}rdr}+jF~78=(xeMF'
    'LS{VmVoRy<tO`FJN4nON?ngKjnuGT_CudZpGeLqbgB5s~r_1S!Ibr{*CiDA+YV|~~o#Amp;e$&KPI2ykb&!_29NhZ&V}3l$_~4UE'
    'WEzD1#5((FvY*Iz_;Z8*r2J=m=3IPgPq%KLjt>OOn14FmV?RC+4y#E&P<WY~74+%X^#PWIHkpzt&?Q%01)5X=O{<F2ed-JvR!80s'
    'lw}2sWtA<wLMS0{z=>+eNEjcFQle8*UDOM<L^YNHOf_Z$p$cb+2*-nz5a~_4RJRtu%M|VwxtJ)o0vxHr>&MCLm<lN~VM-JZR;b{>'
    '8}L&_YK1|eXe)<8513&qt($c9NpoLM=&4L$<sU0~V>QbljjIu9L7lRjT6QXg?UeTsQl$!)g`fIaV?j$L9NJ;>ugnyQ<}|iJNsHUK'
    '2CdSt8B(|gl7xubVOb!WEV@AG*r*S-P?`zZ#ey!WG|QE|DU+=PXR+10NElj@CKHk4uT#91=Zn?p`68r?8dqVB)Nk$DVJmq~xtNQw'
    'e8sATa2GmYxwC@m^s*Y3+_1NRBWsMSj)B?t`^&c9UKYR0f9?CtR7bS?aMBt}%)H(Ygv=24qk7ui^ZI?hL(xyt6qjwcQD-EJTg?Y4'
    '0_s%e)4Sk6Y5D5wdH7iX@(wlZDG*7vHtCT-4;<I>T-!vBgFM#>OpJ-HJ0Xg6N(>7^dp|;sVUo!A2zERZ`4;v)@St?79f#Q-elgn2'
    'x9*SXIlMMwWlM@exTyAq)+i^D>GKu^AeD-W%~WG>vdTok#>BFKmxgO#gW8^9M<${nb*M#cGt_O}AXel!z8;1?My_Mo5yg>B+<>iU'
    '`&}yhY`H(xZOvVY$##Ug<05)jB>ccfK@@rj>7HYRl(>Ev1)&!jeq>XF*ggpj$Mp?tI-Y0gw(o|4P2IqB0ceaif`n?S#^t!d`HcAs'
    '%*8pZsqo!)VQ)4uXJolb_vJK}8dMsmWe3$!x|bkS#^_LvQ0-e=nh>5Z&LHeLCDE!-+dPEl8o!l&At{m59zW4if=ZgDB$d3nU8Vn#'
    'S^&Q|UwpQ_Agr2g#mWc|*&g8;UDd``SsRG1a-8y^s_W)S$5Io%WFBu+5G(da;<9vAmivitvO->j;I{bD+r?x-VVPX5hDrp?V@MI9'
    '78<37MT_YQMi0&}=)Pj8CJ~c|!Iz7R^QAmmP2X|Ri;GxJm*jI6WCiDoMXZEJs=A1J*J0DinSy-87tN$8I_)rnm;GVlTb;e*LYs8#'
    'O13}*@NzYsvAj<P9$!v;{78HL;rk4hyLX=6z4QKrJ$ZlfU;<B`fK&J6{@rKAkJV(x6xoGhgKFVS37MDYU&M7WO)42QoX}P~L}Lw$'
    '?2fCal?jYu!&u9zzlqatW)0;ZOdMZ<C1XaiqpVR`{}j0|DxHR6n^JiTOHGV%%hC1n=#_e!>gc%j=th!9$Z8b+@#?#)@3RV#E`XX@'
    'Xq*ie*GPQVYdG*EQ`oZHKvrCm4wr=ck~x}Q234A)vGP$*y`;kKF#h{Um}1GKD~eEB;w4OdrDe!aJe(E=md{;T>blUNP`kjP9Sh(z'
    '32{oE+?CH<Yn;|uckZdP()3<EK@9ngVBLF~{dzj1F&D6OLA@$Lr6Udch6r^&RZAx#A0nDAz{`~72sEE8DLc(O*`irnKv`}Z7g6#f'
    '5=LVUO!6E)bVkF|)JxPL(EAd8m%SnWlFnD7s<$SiV$Oy>Tl{RUS~!^XETfVYgUlEz7$-HlgL1DVK(+k^n$^>lN|Ktb$(k`iNzUBW'
    '=>okZJbp)_GL@-IL62#F@vg=bm|0n_JlP3vv$pT39T>3>dz+76w|<fYV0nvDU@7Y24CjJ69%tT0{yHB|J$EW*QJgr5nH9?mtJ&|G'
    'p`_b<Q|Cod6TJQhV*f>2_p5LYY6ma*92H_H<+^xQfOaTz4aRDRy|V338GnoK3&FQG%8vdMebWo_YIaUS<+|ZGZJ`24<{AiisHzwx'
    'EydZLW^!fi>eyDKv&4j#{M(c|;D>zm^=Q43^ToVjM_mp-VwzMQa@cfkRK`?Hipnupb*Yb5b0Z(J!9`B4aTh9M;{p)5)fp?zNQ)Fg'
    '0jM_HP?b|cdE8n}fBE<1Rzv!&ER2x%QA<pPyPfJuxX>Hpiv3YaQ}Mh(?J)gaB1Z})XOvQ^)?BA1rw4NXH9m8ZyRAtX?a@)g(wb77'
    '>H{%R#&Z0|9N^@OMK?goe6eTlGD(@A8Vp6BYZI;_vva|U^RR-<WPHju{-rh>BQ#q70~z-VK|}HZz555|^ox27gb$zrhObn@=ffMS'
    'Ft_dl!v1Z7A}_E5Bd`cUhOYazM<a{4Y!|nQiRsve8xq?!sTW3pNqi$97B!J!Qrq>B>R^~MLA=bp1CFATK3u&Xpi`H30I(^jPR})w'
    'Wn0K10kU*}RJVxbgn{W;0oDU-JFf0{7K%X08fKtVXhAF;MTTQkkE4+RoKGB7o5x7CMpX$n)z9VatI^e(5uuh~bXu#J(?;p>P^#dp'
    '(k|JsoTvkFB{5g}$-Bzf$v)HaYw2?0Vet#;VH?_QtvZ1EBo0B{7RWNL5FigF<tCs>XzO%mz8AZ0|8&iW6>TPD6_winYsTBW9>^vW'
    'S`)zGXS@P5`4rC+PBNdpX_^<7DJv7bx`jpT%iiW`6cUCDx?J++N;>Aic5*=rSBs45Sta{KdgQ=_{hbUlQftl9;jXMQKzwj2U++`r'
    '{i}ss-B$tE&L*~roT@shjSE;JS9OW0b>vVyep?+mwDph$s!4O_DlcAsriB8`vJy-+pAyS1<@HJ!RK@hV`m?1_b-3z=LB%^g&8>U`'
    'POCk5`QcNN?uCtg>76s1{f;^n(JF~nW?A>RebjVjdYdL{kxEbBY;#VgxH%(_b;~AaaG4xxA7vToo-0~r`*C|7#)&$Ap?wX!I<H=t'
    '8QP(8W;Ke3WKL~fP%4{!>*E^5uHO{o`Q@2U7xkyJs)?7gsKxwkp$nSs<BE4&Cn|B&$YhbZote6xquEG9k#@~kr#HB%aW2#YsuSPR'
    '0+Sv^a;X~<SIKFkJkNjHqGGO4(v+04lrfvLBG%dTZ)lhnp~`E=l%;Hv#Hh09r2Mg*IplKn@*HSO*jhG|;tC70bK8`KJe6A6tcW))'
    '<GHOlV!>m&gk`a+FnBpS9;pjvDu-?fo?V-UR@;V7+lFq-hFGr<Q?gmNSkNR}uMy~5Xw3dJE#dSjbW*ZHy(88XwzIbE;vqa9d9u8j'
    'qIOIX@7;O+?D73aFu=pfqY`e?YO^@H8f(YL+Rx$7@xzDj6gt84Np9;4ub2;T8j@FO=m8|XQz{GNO?V=+sSz6|W?B6(^=$$&3od7D'
    '^O35BKb_6gZ`oP8b?>;oxLjtG7q+qjq0sH;bJhyx@$C=!-}>zj7nD8vPftIaUMR*C&h9Of{vH9g--S@>@{I46KPog}>$GaJvbRcV'
    'v6r>PVhxnEVlNe>N?)ldC2!tDg!hHr;#DfJ)#}sF&u5olvE?xF7PaKyEgEUUTh$VVx2T~`_Pzs&@;)_m`iObVg@@dSt`U*=eSF%2'
    'nmBQ*^i+qYc3{++n$!|GZla`c{8~ZY{AEkp3LR<%kk@ULxWb>+iB#O6L89VDH3AhkP|8#Oy0th7T~tVmJ2=xln(Ez~N())3cf~>u'
    'o)_nid2#QU9oaQz2ZD|HY0_ieMkhG=cap2;b+zN<w5+jdoH%y;g7r^w(%k5d`FU4kY@id1{e{_k_)izd;fG9(`H4_tc68GiJMM`C'
    '&s~%>Plk-o{L22)bC_}cS;qw%o+QSy{CwG%*Cg9YyA60`&}D0_k~tNaDqL#Vhp8SwUv~gw-2u#X2e8&1z+QI%XWaqZbqDa)9RQ=X'
    'M_5}H@!G<O*Oo@Swm9Oo<q@wfka%s0#A}NrURx&hwPjMr?Ua5c0=?-w^pr<tr+E<dS=m~8OsrNoExTa@p!DQy#ZIX8HbCwEcEF0X'
    'b=VOoo)3&=yW-S?H*W|O2iIkr0o8+Ni?tn2vNpQGZx+g(`yN}}>62Do3f<=nX|vnc?EGu}4vaRt@yrpi>wG%2-sMxSSW@5XjP*{G'
    '<XiMQ95UW<aGX~rtfn#XpJe|M#4Z_Kw%IfpJ~=<TIhESF^u19()}6Pl%CM?;kcz;LOJg@`z~TwMxXr24(w=&oW2L1%jh06|OFNsb'
    'PH&cWwOXB|EbVHyIxAV))lr;;+}zV`cfPi?FQ1Ifr%@~V#!_KseesEo6#iRzBBd5NUma{%lVVvL)sY4l;Sgz-1W=*0EVsy~+#d7%'
    'N-MXwcC5s4;E9@kqj3$FCUJTXaay#~al&Vq(UL6kD9I)D8&u4zj*?u{IwR$VJI+|G2bE})dG4z(<<g@iofBlY3yI2+O6O(X#u$WU'
    'QsXkXkjjIQLJJ;+<SAMff5f@i)ARYP8iE95MP}#H(X&t__5!kyN9>`DdFsA-?$4$#;`?HKvYake-;Ku@Rn|lkKq|v1QLjKyS3aT)'
    '!O~9E$W_%NtzhimGay{7TlV4wxThh_rbEkqTZjdfs=hpdq<Wh9!2bkJ@9(dEc>T@mzlC7w2k!ie%obey!sE#?uIzy=4gG(>iT{Be'
    '%mVH;8~P8oR8J)yuo{8b`Hhc!(GF#i-cd^&?r|LA@r2;64B{>MGu#pAZ1@!NQqWifbu!=hwLHQ|;-LTg>R(wbbM@O><=^x!aHb(y'
    '7We(YiTWLnY1`2BBTmzFm~6OqBsIE`G!5wh*gx<9^?U90ude<CQQbH2zi%_b#riUjyE1Y<OaveuDE}85_5Z?%Kfr*0P9*COSN~7r'
    '5jV_~*MG+Y-uBQ|PXlUzO%2$n9Me6ye~;;n1^orgztci(Qg)Qg>2wZ2tulr2-h}P7)Dq|+Y)czvEk63o$s=v@*Y}@3d#W8ig`n;('
    '(?lOUdHk?ag;lX7=>YHrrk!tVrHUzD))c$F@D2-gOz%zZfqF|m_vFs~r<21w?>&C<46IIEs-M@nkOk$x95WJX{8&Q)vh=2T@GZ2-'
    'qxU;fEB3g{)JpQCduo-a6@uokQY%RW?5Pz~D{+h)Ct}iW=V_IOy&EJ|(=6PRDkD|X6nr~Kb^p=(lfTxc;g_eygVeI!Z*gs70V5zz'
    'v9WNFQ&t)M{^aT1Bgtoy<7KkVF7olyLue!w&dQO~=qA1NI)5PjM7jB)5FKUJ)HR>+$&A-&lkgXp%T<>zN_xsZK8DY!eU>t^P2ybc'
    '&_=?Nw%SW@na>xmG>C1dXJ?ly;?HQ)oGX4VKkmO#MJaoBfjI3nEa)9+e0`wHWV0>ZC4Jj~pLEmmZbKu`mijx2K#wU<H%L#EHX~g<'
    '=E#oWmK0F%dk-4<BQ|aWD{HtmP)&rr2B12Kw6s@iFbCpn2Ql3uyk*}g;dlJYI~AuWxpPNyJRf%$c!$<rLq}sgxYrOD<0K@=HsPJm'
    '=_xx8CEetod7Oof|H8K7*tM3P&{82qHqeVpvIxs=Zyak@W6aWN(?T#%iUp*H3KQ)=KfeD+edNR$|HMg#(QT6dJ3;R3q;f39?MIW3'
    'PK1Ii7DTW|iJ$!LZH=4=M+qO*G3`zaEd&ZFkRUU^yqqrRQcJmz#w@Q?Gp?Sr@sz7hwVfpG;|K4TNy{GXC~4zqT%Eo*g0zpH>}Oho'
    'I3$)Ksb!i{wH~XqTvsT{2XWUDn0KvK@2+^h<wP)Lx6j1i62`1fQcj2^R}H*~-#>oVfTFnX`-|jzU(`UvM*SlB=I#9RM?1iJm7aa$'
    'S<e+mne{cQV;ii`KfepCSJ{C*>o?8%wT#qWhwg$7Z8DnMoiwR0B9f2Ms7$~;+Zqhs^|OsBiZTJ;db8DJtP-{z?)kO@Hs=jgMo0YB'
    'p}?>7&dD4`AYhrtLL>2U(o#5bKxmjhy)GA!-SX5J^YKP|8@7|-Tg<?Q$Za<mxVL6%1~$ZBdj{^!+OF#-;nrLRZDVYdw=eo__$VWd'
    '+=r9j!JHFEJhzjRpl}3eOrZEqZuT-~Mo!kGpKzyfLRQr^#Ygq@oqP$>mBX!ZxV0GWgwSDEvZ^$OimdItkO3*rKB%NTd#RwjsAc4o'
    'FC1{m8|<>26rkO*m^AozWmysJ%o{lm$Gbr7wli~s)ZWj%otb+o*Zk&5!?x)=onKt8Iw-fe{oc#yKw{xk>DFWxu1wvNx)-Ti8;}i?'
    'dT&LpN6Sq^8Xrkrune92i3;lkf4}fN$xr5$Z%L#0K`GB!97lLsLz1U3okA^mIR$d0h_$N1RMSHc`|fk(W>F?>TC$0)HHc^vaWk+<'
    'b21M#fv#)=(EvcV_LO!4XhC1M2D~hb+Xuc>zgs6EY10;<elTTVO*@uZ*TUCK)9Zw<Qor7Uka?eLhPX9puL<Jn-lIC|3azgV%4UjQ'
    'Ka`zBR@UwM;qF4_Yl2(c22@92-tHP8YbN3KK-Nh*iyf{L)^_CFDy-*U%!LcWWY-q92<5ZO*;*_)R&R7$CIQ;=MDq1G-jZDT#;;#0'
    'xZr>BZrLfX4Zc1&U(o4`xe$IWXhaw6PUJzz)<SK*tz=s+VT9Ng)?b;~M)vZ-Hb=+WYdzmElD3e`JxST=;#uKxdQa+UwxZuAy;<qr'
    'ik8XMrve4DiULlztfpY+Nz@{#@D`9LfhIVg&ElM3Cn2ize!B?N!neEm1WGG7YHqOZS~N4fKCio8`%NKY#}b*hmxycoY#XNIo8Vlu'
    'BjvS=<W7?^n=j{=i&jg{#T+olFYa1gwP7dxwpe6LNgt%gLbO<541@*7!nfm><#oomMQOP)ILSE>lUuydyoT5xCI@CD&9!hEMeNpX'
    'e&IumO=qHaT^QICy${jTm8^8xudPDZ^6F*MPEZg+JK<^4?qWvfrAFzabfhd2J*|LNd6$m5pi8<cZ?X}d7TaYPH&)uFZ<6-$!SzD3'
    '_(3{aGA&XpSM<wOVNBWkl&-mwRdrW2DSch0qa{GdnpI(G7_6aXGG6u2`h0}SyB4e8Ot||le<!o3?fPr`CF4vfk@@_5rTJ8gzY)rh'
    'U=n8DJfvTqrZ>_T)n@$gP@JaYSkPq$Q<ld}L6YHB95bK49fr@8x>VH{KadN>IKK!eKEI^lE8;SkYJF_5ZwW~+RW?jXxYD;;k&y2o'
    'VM1KW3CB-+eyS?;+4YB~i_3YN<&t8D+>Wqp4HxR$H8W!LFzv08Mevf{iO_A1mcVVEt1@u617PAPEY82^MpmKUb%EQ3tUCa1vu9re'
    'Zi7Qvl^?cMD|?tYh2n$QAIxXNQCE7TeY=nY9G7lV#yV`1UmU<La&;{Lc9EnUz?&gL*|Tnfly}=Ew*+9j2-UR%+eN_2z}^foOS0?T'
    'Ok$Fe-==*@!0coSuMf;lCQt<PW(ZXhx<%j~cato!<2LzL0Jw{c?F7JGq^%0@%@Db0LFwPn<`a8coO;@TdrQn7#P@K-4sJp)8vay+'
    'vBf<k=Znvl7bI8<SJe!=iMXmJ=MBQOc)^kKVxt>`sY-xv9;Pbsy*Zd>RhBC8ZBa-0#^I_G;G2l6N`!9^uFK#hJtO&ZwJ=v&-bn0K'
    ';{A4DuM+s1h<*9aI;G&38{S0RRbu}(;I0z-8;E=PvSFpnmmA(h+*LCFHsG$3`5TCPd<9H;|4GCBM%gtfHxBRm8**+g-u0I*-5|Ux'
    'HzG7-Rm8g!ZX)*enU<T5eSP-jMq<y#Z4`Rm=%(S^AnG>~=LP}4DL5xL7QF&|BXT*b(dw0!Hxhf5sJ|W9tAze0VxQC*E9E^cPQE#q'
    's$~1-VXBhjn}g}lx9Yy3c&~jg>l=#q+E@L)DR^(@;?*}7`yno%d~>lM;^x&i3;T8MOnlQYZFOJWjli`3g^F+3+#TfJv^NsxHE*hV'
    'BXM5ydbKyKekVVKx1m0(bP~YL!o8th>qg_=P``B(areoLpXDtc>)Ry$l0G+_B2AOx?W0K3RJqv{sU9xg(qxp6#J!=^XlX>=5^A(G'
    'D>srFRXxyQ($sZ+TWHkX^t^pE>TZl~6pfN_EI#SJAvPC|xxYC$H^k;Q66c24{08FO!f;4i-&iWN5c{`)3N0qWjiN$+3~F+gR(520'
    '?V_=)$Bm{&?NahvM~&JA=9^9p$?^V;bEVUn{x^Xljq~NLqe$bNx!DxqCpb22@|88dsWfPuAa4N;8mGh!rNNAUs^zXQNr#(Ei^h5J'
    '7SW<{e%xSMkoYv;#=XL-4mX(=?QF-}L5p@a<Yv;MdWm*(AR@m*`=-*PIShHb=+PX6yfO4hfaj1LEPpwhuGl31<t4i$=isOBB(i`1'
    '(X+?Z*V=!%^Wgd9>ES4?g&&PEJ1ze4!-w~u{q+9>;QIDu'
)
