"""Exact-schema, transactional reset for an isolated migration copy."""

# Captured from the repository's supported v1 household/configuration owners.
OLD_DERIVED_SCHEMA_DIGESTS = {'household_accounts': '8f22715e80f1fa4c5b3479207da8e3378920beea3a14a576abbecc9594c13c05',
 'household_activity': 'de5e53d823d52261247ae07336bccac104895aa73314f212744705c7d3c8ea92',
 'household_adjustment_reversals': 'dd3d3821caec21d842daf1b5e58538e4e9043a0785dc2be75a7061ea840ac52f',
 'household_adjustments': '93e406d2c3737f7f49ebb6cb8759e62cdc80904a6d1e23c0b6d9ae873db175e5',
 'household_assignments': 'fef17298cd8bf08c2811dcc940c605aba0d95f5e25071f2780845018ea0f5205',
 'household_charge_inputs': '8c23831980327babc0e1175a76d7f296e1fa57ee366ae2d792522b47e3801479',
 'household_charge_lines': 'd446d3d26e9a8d6667afc438dfdea5e1e1b7e9b9f1507651602c067f85f1113d',
 'household_charge_provenance': 'e1ab0307eef44b2d982b0dd4366a91f389f25f5be55ee3e4976646fa43c678bb',
 'household_charges': 'b6b61206065f8bbe981c70de5957025105fc8c0ad1314c1670b3a14bdd554ab2',
 'household_component_bindings': 'e0233d32bbe4b75b4d9074aa3f0a4efac67c503c72e77dd2ef57be1bbbb6c3db',
 'household_migration_charge_facts': '2b51b7352febc0f9c9dcb5075116a0dd956cbb4146f3687755bb2d5760c2573c',
 'household_migration_households': '8b001a58bdc4a581465abd0f684c2e965082e133adc588717beeb27658923769',
 'household_migration_keys': '792377b5fb0fe35e566083718c6c1ee030610e96583781bf62771082aa46242a',
 'household_migration_runs': '5c18279745b852983ed1bc9c28f3d3de2321a9ace1ccb483997f5040b9238bb9',
 'household_migration_source_rows': '3c4647c2af0559936a5275b6e42bd3771d8fd92eacb4c88f4f5ccbbf8fe8c1ac',
 'household_migration_streams': 'b41a4d33741db48144bfdf14f451808aa163358a8935bc94ee41be4fc6d11466',
 'household_payment_reversals': '2f3c0f598c98d390f43cf8a68f20430b2fe0ba860bfdd84fce2b494acdba1065',
 'household_payments': '704c7240518b5a9a7e113f76457f15a9e4458d9f8bf35e7f394c217ff52d9577',
 'household_periods': 'd21af4eb2adf720db80946128b58434e8ae38839ed5a719886626efa7306dd37',
 'household_plan_components': 'b727ac7450ed0260614832e42be58e7486f4cf5beb59214db3c242053e35b129',
 'household_plan_rates': 'f53768ba63d3b357a4565646320d7ec65e0a2a1f156b08c07d5224dd65f7d79a',
 'household_plans': '82bad617a99ab30fe7710d9e48489b2f9c2997e3b71834eddd3360080a07fa4e',
 'household_quantity_defaults': 'ab0f560cbcd34a92191377cce0a37c867740ed54a28aabcba068905e9ce8d6be',
 'household_schema_versions': 'e5546fac6dd0e132e2b184dd05c87fab58fc8e095d2265524ab50bd588200ea2',
 'household_services': '406266ff9f92fc243a8a4046117fdb7c49c3346a9fe24dbf30a5e10e27179f62',
 'household_skip_reversals': 'd131c5de3e6081d6bdde62663bb73f54747ecf7174ea3a11aaa26380abd7d92c',
 'household_skips': 'b963e11a4ff0c868752f7c17df55ecd4fd41212d4797416b3ae909af566ad84b',
 'household_stream_collection': '85f649c562c3a4a7b8210373c0446daf017bf4ee9ccec54542ffc06a27d4de01',
 'household_workspace_state': '08342b9a3296442d45f6e064bebba8d90bac7f276e9705955754292c6c7c40ac',
 'household_write_scope': '0802925541ba9e5d7b00177dba5e71fc546585bfba53b0ed76ca8ee7099c15b6',
 'utility_account_metadata': 'c5e80f76fae81823443a3d988c69f47ed336a52890187279225f175a16b90182',
 'utility_activity_metadata': '0cac0b1fcb81366837da54d1e0ee4cb05847418ca33a68a950f7a37f6488cf9f',
 'utility_agreements': 'db864c45c8b9cc3ea5e87e6f42aba0c7bbe19ea6b5d39b055b3433108184f9fa',
 'utility_assignment_metadata': 'a9dc337a9b5120ac403cb0c67afd6855679f9768edc61b4bce3cbd43fd6a04bf',
 'utility_compatibility_issues': '5ada12fecc604731d2cbb26637747f590935cf0d77c37947c91995d7e423c754',
 'utility_configuration_schema_versions': '19bfc9f4dfecfedf0f64e70100fa9caaed2ba142ce7f435c933100d0636726ec',
 'utility_connections': '48de4b8c3180953769c59c1b06446b61779ecf8b6e0870ead7516d5a6cab14f6',
 'utility_measurement_bindings': '51db4f445ffa94f01843d54ea5ee5ce27638f9d06ee48b96e36ea745711feeec',
 'utility_meter_capabilities': '15dc1fafef3772b118768b568e174d37d447da6ac9a5a6932d5938c4cbe066e1',
 'utility_meter_metadata': '90348488a977397260514170ca4ae72f1526ac26179d3f1de68485cd7fec0774',
 'utility_plan_metadata': '82aa49097d20c53f1a1aff8c6dc63d565555bcda1aee871a0727cc6c272ed8c9',
 'utility_plan_roles': '1a831990dbb40a68b5b4c2dce1eded4b347ca21d056bd42808b8f7191d5b46f1',
 'utility_provider_offerings': '2a4acbdc4562ff7e3466653d8cb44a62ea86bdfba303e92293cf9c7518e8c724',
 'utility_service_types': 'a682b5d6cdd89d77df8801168f56b215e89101b298fb39d4928286fe46bff47e',
 'utility_source_terms': '1edc3a3c3833579347b861152700bbd7ad35e2be721d80882f2720fa2ca78774'}


def rebuild(conn, *, failure_injector=None):
    """Replace supported derived data in one transaction on an already locked copy."""
    from dataclasses import astuple

    import db_household_migration
    import db_households
    import db_utility_configuration
    from adapters.household_migration.rows import quote_identifier, read_rows
    from adapters.household_migration.schema import read_schema, select_supported_schema
    from core.household_migration.encoding import canonical_digest
    from core.household_migration.families import (
        METADATA_FAMILIES,
        MIGRATION_FAMILIES,
        OPTIONAL_TARGET_FAMILIES,
        PROVIDER_AVAILABILITY_FAMILIES,
        REPORTING_CALENDAR_FAMILIES,
        SOURCE_FAMILIES,
        TARGET_FAMILIES,
        UTILITY_CONFIGURATION_FAMILIES,
    )
    from core.household_migration.records import MigrationError, TableInventory
    from core.household_migration.schema import schema_equal

    if conn.in_transaction:
        raise MigrationError('Rebuild requires no pending transaction')
    inject = failure_injector or (lambda _phase: None)
    names = {r[0] for r in conn.execute("SELECT name FROM sqlite_master WHERE type='table' AND name NOT LIKE 'sqlite_%'")}
    versions = tuple(r[0] for r in conn.execute('SELECT version FROM household_schema_versions'))
    if versions == (1,):
        derived = set(OLD_DERIVED_SCHEMA_DIGESTS)
        for name, digest in OLD_DERIVED_SCHEMA_DIGESTS.items():
            if name not in names or canonical_digest(astuple(read_schema(conn, name))) != digest:
                raise MigrationError('Unsupported old derived schema: ' + name)
    elif versions == (2,):
        derived = set(TARGET_FAMILIES) | set(MIGRATION_FAMILIES) | set(UTILITY_CONFIGURATION_FAMILIES) | {'household_schema_versions', 'household_write_scope'}
    else:
        raise MigrationError('Unsupported household schema for rebuild')
    if versions == (2,):
        try:
            if db_utility_configuration.availability_initialized(conn):
                derived.update(PROVIDER_AVAILABILITY_FAMILIES)
            derived.update(set(OPTIONAL_TARGET_FAMILIES) & names)
        except ValueError as error:
            raise MigrationError('Invalid provider availability extension') from error
    source = set(SOURCE_FAMILIES) - {'household_schema_versions', 'household_write_scope'}
    archive = {db_households.HOUSEHOLD_ARCHIVE_TABLE} & names
    reporting = set(REPORTING_CALENDAR_FAMILIES) & names
    derived.difference_update(reporting)
    if names != source | derived | archive | reporting:
        raise MigrationError('Unsupported table population for rebuild')
    tables = tuple(TableInventory(name, (), 0, '', read_schema(conn, name)) for name in names)
    supported = dict(select_supported_schema(tables))
    for name in source | archive | reporting:
        if not schema_equal(read_schema(conn, name), supported[name]):
            raise MigrationError('Unsupported source schema: ' + name)
    if versions == (2,):
        for name in derived:
            if not schema_equal(read_schema(conn, name), supported[name]):
                raise MigrationError('Unsupported derived schema: ' + name)
    if conn.execute('SELECT 1 FROM household_write_scope').fetchone() or conn.execute('SELECT 1 FROM metering_write_scope').fetchone():
        raise MigrationError('Active write scope prevents rebuild')
    preserve = (source - set(METADATA_FAMILIES)) | archive | reporting
    before = {name: read_rows(conn, name)[1] for name in preserve}
    try:
        conn.execute('BEGIN IMMEDIATE')
        for table in db_household_migration.FROZEN_SOURCE_TABLES:
            for operation in ('insert', 'update', 'delete'):
                conn.execute(f'DROP TRIGGER {quote_identifier(f"household_migration_freeze_{table}_{operation}")}')
        remaining = set(derived)
        while remaining:
            referenced = {r[2] for child in remaining for r in conn.execute(f'PRAGMA foreign_key_list({quote_identifier(child)})') if r[2] in remaining and r[2] != child}
            leaves = remaining - referenced
            if not leaves:
                raise MigrationError('Cyclic derived schema prevents rebuild')
            for table in sorted(leaves):
                conn.execute(f'DROP TABLE {quote_identifier(table)}')
                remaining.remove(table)
                inject('after_drop')
        for name, definition in db_households._TABLES.items():
            conn.execute(f'CREATE TABLE household_{name} ({definition})')
        if not archive:
            conn.execute(db_households.HOUSEHOLD_ARCHIVE_SCHEMA)
        conn.execute(db_households.DISPLACED_ACCOUNT_SCHEMA)
        conn.execute(db_households.METER_INSTALLATION_SCHEMA)
        conn.execute(db_households.MANUAL_METER_BINDING_SCHEMA)
        for schema in db_households._TERMINAL_SCHEMAS.values():
            conn.execute(schema)
        db_households.initialize_reporting_calendar(conn, reporting)
        db_households._guards(conn)
        conn.execute('INSERT INTO household_schema_versions VALUES (2)')
        db_household_migration.initialize(conn)
        db_utility_configuration.initialize(conn)
        inject('before_reconciliation')
        if any(read_rows(conn, name)[1] != rows for name, rows in before.items()):
            raise MigrationError('Rebuild changed retained source rows')
        if conn.execute('PRAGMA foreign_key_check').fetchone() is not None:
            raise MigrationError('Rebuild foreign key check failed')
        conn.commit()
    except Exception:
        conn.rollback()
        raise
