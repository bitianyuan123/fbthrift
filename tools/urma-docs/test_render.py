"""Software checks for document links; no browser or performance workload."""
import importlib.util
from pathlib import Path
import tempfile
import unittest

import markdown

spec = importlib.util.spec_from_file_location('urma_docs_render', Path(__file__).with_name('render.py'))
render = importlib.util.module_from_spec(spec)
spec.loader.exec_module(render)


class RenderLinkTests(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.root = Path(temp.name)
        self.first, self.second = self.root / 'first.md', self.root / 'second.md'
        self.first.write_text('# First\n')
        self.second.write_text('# Second\n')
        self.checks = {'local_links': []}
        self.output = self.root / 'output'
        self.output.mkdir()
        self.links = render.Links([self.first, self.second], self.output, self.checks)

    def rewrite(self, text):
        parser = render.RewriteHTML(self.first, self.links)
        parser.feed(markdown.markdown(text, extensions=['fenced_code', 'toc']))
        return ''.join(parser.parts)

    def test_cross_document_and_local_anchors_are_namespaced(self):
        text = self.rewrite('# Title\n\n[local](#title) [other](second.md#section) [chapter](second.md)')
        self.assertIn('id="doc-first-title"', text)
        self.assertIn('href="#doc-first-title"', text)
        self.assertIn('href="#doc-second-section"', text)
        self.assertIn('href="#doc-second"', text)
        self.assertTrue(all(item['ok'] for item in self.checks['local_links']))

    def test_fenced_pseudocode_is_not_a_local_link(self):
        self.rewrite('```cpp\ncallback = [] (TransferResult r) {};\n[not a link](missing.cpp)\n```')
        self.assertEqual(self.checks['local_links'], [])

    def test_line_reference_generates_locatable_source_and_validates_range(self):
        source = self.root / 'source.cpp'
        source.write_text('first\nsecond\nthird\n')
        target = self.links.resolve('source.cpp#L2-L3', self.first)
        self.assertTrue(target.endswith('#L2'))
        saved = list((self.output / 'sources').glob('*.html'))
        self.assertIn('id="L2"', saved[0].read_text())
        self.assertTrue(self.checks['local_links'][-1]['ok'])
        self.links.resolve('source.cpp:4', self.first)
        self.assertFalse(self.checks['local_links'][-1]['ok'])
        source.write_text('changed\nsecond\nthird\n')
        self.assertNotEqual(target, self.links.resolve('source.cpp#L2-L3', self.first))

    def test_svg_internal_ids_and_external_links_are_untouched(self):
        parser = render.RewriteHTML(self.first, self.links)
        source = '<svg viewBox="0 0 10 10"><a id="node" href="#node">x</a></svg>'
        parser.feed(source)
        self.assertEqual(''.join(parser.parts), source)
        self.assertEqual(self.links.resolve('https://example.invalid/file#x', self.first),
                         'https://example.invalid/file#x')
        self.assertEqual(self.checks['local_links'], [])


if __name__ == '__main__':
    unittest.main()
