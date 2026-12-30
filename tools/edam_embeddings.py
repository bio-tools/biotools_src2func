"""Build and query a local semantic index for a frozen EDAM snapshot."""
import argparse
from collections import Counter
from functools import lru_cache
import re
from pathlib import Path
import shutil
import urllib.request

from common import digest, need, read, write
from edam_index import verify

MODEL = 'Xenova/bge-base-en-v1.5'
REVISION = '4d6cd88e18e51a5e020c2c305726d76ada9c03cf'
FILES = {
    'onnx/model_quantized.onnx': 'c9729cc84cbd0e9fecc759505d2be65916c9fe05222d7ea26c65fcb3382af38d',
    'tokenizer.json': 'd241a60d5e8f04cc1b2b3e9ef7a4921b27bf526d9f6050ab90f9267a1f9e5c66',
}
VERSION = 1
BRANCHES = ('operation', 'data')


def check_model(directory, download=False):
    for remote, expected in FILES.items():
        path = directory / Path(remote).name
        if path.is_file() and digest(path) == expected:
            continue
        need(download, f'Missing or changed {path}. Run edam_embeddings.py with --download.')
        url = f'https://huggingface.co/{MODEL}/resolve/{REVISION}/{remote}'
        temp = path.with_suffix(path.suffix+'.part')
        with urllib.request.urlopen(url,timeout=180) as response, temp.open('wb') as out:
            shutil.copyfileobj(response, out)
        need(digest(temp) == expected, f'Checksum mismatch for {remote}')
        temp.replace(path)


def document(term, terms):
    parents = [label for uri in term['parents']
               for label in terms.get(uri.rsplit('/',1)[-1],{}).get('labels',[])]
    fields = [term['labels'][0], ' '.join(term['definitions']),
              ', '.join(term['synonyms'][:12]), ', '.join(parents)]
    # Include bounded, outgoing scientific context. Inverse links can span
    # hundreds of unrelated operations and would overwhelm short labels.
    fields.extend(term.get('related_terms', [])[:4])
    for key in ('has_input','has_output','has_topic','is_identifier_of'):
        linked = term.get('relations', {}).get(key, [])
        names = [name for uri in linked for other in [terms.get(uri.rsplit('/',1)[-1],{})]
                 if not other.get('deprecated') and not other.get('organizational')
                 for name in other.get('labels', [])]
        if names:
            fields.append(key.replace('_',' ')+' '+', '.join(names[:3]))
    return '. '.join(s for s in fields if s)


def tokens(text):
    """Light stemming for scientific names and action words."""
    words = re.findall(r'[a-z0-9]+',text.casefold())
    stop = set('the and are that for with this into from using such can these which its has any one'.split())
    return [re.sub(r'(?<=.{4})(?:ing|ed|s)$','',w) for w in words if len(w)>2 and w not in stop]


class LatentEncoder:
    """Fold queries into a truncated SVD trained only on the frozen ontology."""
    def __init__(self, path):
        import numpy as np
        with np.load(path,allow_pickle=False) as data:
            self.vocab = {w:i for i,w in enumerate(data['words'].tolist())}
            self.transform = data['transform']

    def encode(self, texts):
        import numpy as np
        vectors = []
        for text in texts:
            indices = [self.vocab[t] for t in tokens(text) if t in self.vocab]
            vector = self.transform[indices].sum(axis=0)
            vectors.append(vector/max(float(np.linalg.norm(vector)),1e-10))
        return np.asarray(vectors)

    @staticmethod
    def train(texts, path):
        import numpy as np
        docs = [Counter(tokens(text)) for text in texts]
        vocab = {w:i for i,w in enumerate(sorted(set().union(*docs)))}
        matrix = np.zeros((len(docs),len(vocab)),dtype=np.float32)
        for i,doc in enumerate(docs):
            for word,n in doc.items():
                matrix[i,vocab[word]] = n
        idf = 1+np.log((len(docs)+1)/(1+(matrix>0).sum(axis=0)))
        matrix *= idf
        matrix /= np.maximum(np.linalg.norm(matrix,axis=1,keepdims=True),1e-10)
        values, left = np.linalg.eigh(matrix @ matrix.T)
        keep = np.flatnonzero(values>1e-6)[-256:]
        need(len(keep)>0,'Empty ontology vocabulary')
        basis = (matrix.T @ left[:,keep])/np.sqrt(values[keep])
        transform = (basis * idf[:,None]).astype(np.float32)
        np.savez(path,words=np.asarray(list(vocab)),transform=transform)
        return LatentEncoder(path)


class Encoder:
    def __init__(self, directory):
        import onnxruntime as ort
        from tokenizers import Tokenizer
        ort.disable_telemetry_events()
        self.tokenizer = Tokenizer.from_file(str(directory/'tokenizer.json'))
        self.tokenizer.enable_truncation(max_length=256)
        self.tokenizer.enable_padding()
        options = ort.SessionOptions()
        options.intra_op_num_threads = 3
        self.session = ort.InferenceSession(str(directory/'model_quantized.onnx'), options,
                                            providers=['CPUExecutionProvider'])

    def encode(self, texts):
        import numpy as np
        batch = self.tokenizer.encode_batch(texts)
        fields = {'input_ids':'ids', 'attention_mask':'attention_mask', 'token_type_ids':'type_ids'}
        inputs = {x.name:np.asarray([getattr(t,fields[x.name]) for t in batch],dtype=np.int64)
                  for x in self.session.get_inputs()}
        # BGE uses the first token of the last hidden state.
        hidden = self.session.run(['last_hidden_state'],inputs)[0]
        vector = hidden[:,0,:].copy()
        lengths = np.linalg.norm(vector,axis=1,keepdims=True)
        need(np.all(np.isfinite(lengths) & (lengths>0)), 'Invalid embedding vector')
        return vector / lengths


def build_index(snapshot, directory, download=False, backend="bge"):
    import numpy as np
    idx, manifest = verify(snapshot)
    directory.mkdir(parents=True,exist_ok=True)
    terms = idx['terms']
    ids = sorted(key for key,t in terms.items() if t['branch'] in BRANCHES
                 and not t['deprecated'] and not t['organizational'] and len(t['labels'])==1)
    need(ids, 'No eligible EDAM terms')
    texts = [document(terms[key],terms) for key in ids]
    if backend=='lsa':
        projection=directory/'projection.npz'
        encoder=LatentEncoder.train(texts,projection)
        model_info=dict(model='edam-lsa',revision='1',projection_sha256=digest(projection))
    else:
        check_model(directory, download)
        encoder=Encoder(directory)
        model_info=dict(model=MODEL,revision=REVISION)
    # Group similar lengths to minimize padding, then restore stable ID order.
    order = sorted(range(len(ids)), key=lambda i:len(texts[i]))
    vectors = []
    for pos in range(0,len(order),16):
        vectors.append(encoder.encode([texts[i] for i in order[pos:pos+16]]))
        if pos%256==0:
            print(f'Embedded {min(pos+16,len(order))}/{len(order)} terms',flush=True)
    matrix = np.concatenate(vectors)[np.argsort(order)]
    path = directory/'vectors.npy'
    with path.with_suffix('.tmp').open('wb') as f:
        np.save(f,matrix,allow_pickle=False)
    path.with_suffix('.tmp').replace(path)
    write(directory/'index.json',dict(version=VERSION,**model_info,
          index_sha256=manifest['index_sha256'],vectors_sha256=digest(path),ids=ids))
    print(f'Indexed {len(ids)} terms in {directory}')


class SemanticIndex:
    def __init__(self, directory, index_sha256):
        import numpy as np
        meta = read(directory/'index.json')
        need(meta['version']==VERSION and meta['index_sha256']==index_sha256,
             'Rebuild embeddings for this EDAM snapshot')
        path = directory/'vectors.npy'
        need(digest(path)==meta['vectors_sha256'], 'EDAM vector checksum mismatch')
        vectors = np.load(path,allow_pickle=False)
        self.fingerprint = digest(directory/'index.json')
        self.model = meta['model']
        if self.model=='edam-lsa' and meta['revision']=='1':
            projection=directory/'projection.npz'
            need(digest(projection)==meta['projection_sha256'],'Projection checksum mismatch')
            self.encoder = LatentEncoder(projection)
            width = self.encoder.transform.shape[1]
        else:
            need((self.model,meta['revision'])==(MODEL,REVISION),'Unexpected model revision')
            check_model(directory)
            self.encoder = Encoder(directory)
            width = 768
        need(vectors.shape==(len(meta['ids']),width), 'Unexpected EDAM embedding dimensions')
        self.branches = {}
        for branch in BRANCHES:
            rows = [i for i,k in enumerate(meta['ids']) if k.startswith(branch+'_')]
            self.branches[branch] = ([meta['ids'][i] for i in rows],vectors[rows])

    @lru_cache(maxsize=2048)
    def nearest(self, branch, query, limit):
        import numpy as np
        ids, matrix = self.branches[branch]
        if self.model==MODEL:
            query='Represent this sentence for searching relevant passages: '+query
        vector = self.encoder.encode([query])[0]
        if not np.any(vector):
            return ()
        scores = np.einsum('ij,j->i',matrix,vector)
        return tuple(ids[i] for i in np.argsort(-scores,kind='stable')[:limit])


@lru_cache(maxsize=2)
def load(directory, index_sha256):
    return SemanticIndex(Path(directory),index_sha256)


def configured(snapshot, manifest, directory=None):
    if directory == 'off':
        return None
    if not directory:
        for name in ('bge-base-en-v1.5','edam-lsa'):
            directory = Path(snapshot)/'embeddings'/name
            if (directory/'index.json').is_file():
                break
        else:
            return None
    return load(Path(directory).resolve(),manifest['index_sha256'])


if __name__=='__main__':
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--snapshot',type=Path,required=True)
    parser.add_argument('--out',type=Path)
    parser.add_argument('--download',action='store_true',help='Fetch pinned model and tokenizer if absent')
    parser.add_argument('--backend',choices=['bge','lsa'],default='bge')
    args=parser.parse_args()
    name='edam-lsa' if args.backend=='lsa' else 'bge-base-en-v1.5'
    build_index(args.snapshot,args.out or args.snapshot/'embeddings'/name,args.download,args.backend)
