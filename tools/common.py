"""Shared IO, paths and immutable snapshot helpers."""
import csv
import hashlib
import json
import os
import re
from datetime import datetime, timezone
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
BASE = 'http://edamontology.org/'
TERM = re.compile(r'(operation|data|format|topic)_\d{4,}')


def now():
    return datetime.now(timezone.utc).isoformat()


def read(path):
    return json.loads(Path(path).read_text(encoding='utf-8'))


def write(path, obj):
    path = Path(path)
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_name(path.name + '.tmp')
    tmp.write_text(json.dumps(obj, ensure_ascii=False, indent=2, sort_keys=True)+'\n', encoding='utf-8')
    tmp.replace(path)


def digest(path):
    h = hashlib.sha256()
    with open(path, 'rb') as f:
        for chunk in iter(lambda: f.read(1024*1024), b''):
            h.update(chunk)
    return h.hexdigest()


def append(path, obj):
    with open(path, 'a', encoding='utf-8') as f:
        f.write(json.dumps(obj, ensure_ascii=False, separators=(',', ':'))+'\n')


def tsv(path, fields):
    with open(path, encoding='utf-8', newline='') as f:
        reader = csv.DictReader(f, delimiter='\t')
        if reader.fieldnames != fields:
            raise ValueError(f'{path}: expected header {fields}')
        rows = list(reader)
    if any(None in r or any(v is None for v in r.values()) for r in rows):
        raise ValueError(f'{path}: invalid column count')
    return rows


def unique(rows, key):
    out = {}
    for r in rows:
        k = r[key]
        if not k or k in out:
            raise ValueError(f'empty or duplicate {key}: {k!r}')
        out[k] = r
    return out


def split(s):
    return [x.strip() for x in s.split(';') if x.strip()]


def need(condition, message):
    if not condition:
        raise ValueError(message)


def env(*names, default=None):
    """Value of the first non-empty environment variable among names."""
    for name in names:
        value = os.environ.get(name)
        if value:
            return value
    return default


def load_env(path=None):
    """Populate os.environ from a KEY=VALUE file; the real environment wins.

    No comments or quoted values; only keys not already set are assigned.
    Returns the list of loaded key names.
    """
    path = Path(path) if path else ROOT / '.env'
    if not path.is_file():
        return []
    loaded = []
    for raw in path.read_text(encoding='utf-8').splitlines():
        line = raw.strip()
        if not line or line.startswith('#') or '=' not in line:
            continue
        key, _, value = line.partition('=')
        key, value = key.strip(), value.strip().strip('"').strip("'")
        if key and key not in os.environ:
            os.environ[key] = value
            loaded.append(key)
    return loaded
