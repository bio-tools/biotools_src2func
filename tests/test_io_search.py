import sys
import unittest
from pathlib import Path

sys.path.insert(0,str(Path(__file__).resolve().parents[1]/'tools'))
from io_search import search_io, MAX_FILES


class IOSearch(unittest.TestCase):
    def search(self, sources, action, **kwargs):
        files = [dict(path=p,category='io',bytes=len(s)) for p,s in sources.items()]
        return search_io(files,lambda f:sources[f['path']].splitlines(),action,**kwargs)

    def test_domain_calls_and_direction(self):
        for path,reader,writer in [
            ('seq.py','SeqIO.parse(fp, "fasta")','SeqIO.write(seq, fp, "fastq")'),
            ('bam.py','pysam.AlignmentFile(path, "rb")','pysam.AlignmentFile(path, "wb")'),
            ('io.R','Read10X_h5(path)','ggsave("out.pdf")'),
            ('io.java','new CSVReader(stream);','new PNGWriter(out);'),
            ('sam.c','sam_read1(fp, h, b);','sam_write1(fp, h, b);'),
            ('seq.cpp','std::ifstream in(path);','std::ofstream out(path);'),
        ]:
            with self.subTest(path=path):
                sources = {path:reader+'\n'+writer}
                for action,n in [('readers',1),('writers',2)]:
                    result = self.search(sources,action)
                    self.assertEqual([x['line'] for x in result['hits']],[n])

    def test_dispatch_and_literal_filters(self):
        sources = {'src/main.py':'if path.endswith(".bam"):','other.py':'x = read_csv(path)',
                   'plot.R':'ggsave("plot.png")','logo.png':'write_csv(path)'}
        result = self.search(sources,'formats',language='python',path='src',query='BAM')
        self.assertEqual(result['files_examined'],1)
        self.assertEqual(result['hits'][0]['formats'],['bam'])
        self.assertFalse(self.search(sources,'formats',query='.*')['hits'])
        self.assertFalse(self.search(sources,'writers',language='python')['hits'])
        for kwargs in [dict(language='sh'),dict(limit=13),dict(path='a'*161)]:
            with self.assertRaises(ValueError):
                self.search(sources,'writers',**kwargs)

    def test_bounded_and_diverse(self):
        files = {f'read{i}.py':'read_csv(path)' for i in range(MAX_FILES+3)}
        files['io.py']='read_h5ad(path)'
        result = self.search(files,'readers',limit=2)
        self.assertEqual(result['files_examined'],MAX_FILES)
        self.assertTrue(result['truncated'])
        self.assertEqual({x['formats'][0] for x in result['hits']},{'csv','h5ad'})
