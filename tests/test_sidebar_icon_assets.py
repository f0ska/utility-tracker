"""Pinned upstream bytes and bounded SVG document safety."""
import hashlib
import unittest
import xml.etree.ElementTree as ET
from pathlib import Path

from presentation.sidebar_icons import SIDEBAR_ICON_SIZE, SIDEBAR_ICONS

ROOT = Path(__file__).resolve().parents[1]
EXPECTED = {
    'layout-dashboard': '281ab865b4c04dab32a04023473e448f58be6a7ad90769450ac3349d79dc4aed',
    'history': 'a98ff758157910b9fc9d42d5d5dc80c2f4e037afa5f8ea4dee5f5649f03d438d',
    'badge-percent': '9472ab7004b6c0357a02d9a16294c913d809bb0e016a9a1ebc1e1171517fe39c',
    'receipt-text': '264e3ac8b35b5f914333729e40d0de43107765ae636be6eac4e122cf76f6bb87',
    'gauge': 'd7710543a5085c5a61d0bbac1da8b89ef28e541b38ed739357991dff33d475b5',
    'layers-3': '3f6ee11b08c3531016bcd61e3651e60d2b6abc000c148ea793037d30f268e146',
}

class SidebarAssetsTests(unittest.TestCase):
    def test_exact_population_pinned_bytes_and_safe_svg(self):
        self.assertEqual(18, SIDEBAR_ICON_SIZE)
        self.assertEqual({'dashboard','history','tariffs','accounts','meters','services'}, set(SIDEBAR_ICONS))
        self.assertEqual(set(EXPECTED), {Path(v).name.removesuffix('-symbolic.svg') for v in SIDEBAR_ICONS.values()})
        allowed = {'width','height','viewBox','fill','stroke','stroke-width','stroke-linecap','stroke-linejoin','class','x','y','rx','ry','d','points','cx','cy','r','x1','x2','y1','y2'}
        for name, digest in EXPECTED.items():
            data=(ROOT / 'assets/icons/lucide' / (name+'-symbolic.svg')).read_bytes()
            self.assertEqual(digest, hashlib.sha256(data).hexdigest())
            self.assertNotIn(b'<!', data)
            tree=ET.fromstring(data)
            self.assertEqual('0 0 24 24', tree.attrib['viewBox'])
            self.assertEqual('currentColor', tree.attrib['stroke'])
            self.assertEqual('2', tree.attrib['stroke-width'])
            for node in tree.iter():
                self.assertIn(node.tag.removeprefix('{http://www.w3.org/2000/svg}'), {'svg','path','rect','circle','line','polyline','polygon','ellipse'})
                self.assertLessEqual(set(node.attrib), allowed)
        license_data=(ROOT / 'assets/icons/lucide/LICENSE').read_bytes()
        self.assertEqual('1e7290b35280a048667bbf0ebabac1c7fd52a75300e8b2946ac165715997f2bc', hashlib.sha256(license_data).hexdigest())
        provenance=(ROOT / 'assets/icons/lucide/PROVENANCE.md').read_text()
        for digest in EXPECTED.values():
            self.assertIn(digest, provenance)
