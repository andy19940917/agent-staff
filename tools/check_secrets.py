#!/usr/bin/env python3
"""檢查 repo 裡有沒有像金鑰的字串（這個 repo 是公開的）。commit 前跑：python3 tools/check_secrets.py

只看 git 會追蹤的檔案（runs/ 等 .gitignore 裡的不看）。找到就印出檔名與行號（不印內容），結束碼 1。
"""
import os
import re
import subprocess
import sys

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
PATTERNS = [
    ('OpenAI／OpenRouter 類金鑰', re.compile(r'\bsk-(?:or-|proj-|ant-)?[A-Za-z0-9_\-]{20,}')),
    ('Groq 金鑰', re.compile(r'\bgsk_[A-Za-z0-9]{20,}')),
    ('Tavily 金鑰', re.compile(r'\btvly-[A-Za-z0-9\-]{20,}')),
    ('NVIDIA 金鑰', re.compile(r'\bnvapi-[A-Za-z0-9_\-]{20,}')),
    ('Google API 金鑰', re.compile(r'\bAIza[0-9A-Za-z_\-]{30,}')),
    ('GitHub token', re.compile(r'\bgh[pousr]_[A-Za-z0-9]{30,}')),
    ('私鑰', re.compile(r'-----BEGIN [A-Z ]*PRIVATE KEY-----')),
    ('Bearer token', re.compile(r'Bearer\s+[A-Za-z0-9_\-\.]{30,}')),
]


def files(root):
    try:
        out = subprocess.run(['git', 'ls-files', '--cached', '--others', '--exclude-standard', '-z'], cwd=root,
                             capture_output=True, text=True, check=True).stdout
        return [f for f in out.split('\0') if f]
    except (subprocess.CalledProcessError, FileNotFoundError):
        skip = ('.git', 'runs', '__pycache__')
        return [os.path.relpath(os.path.join(d, f), root) for d, _, fs in os.walk(root)
                if not any(x in d.split(os.sep) for x in skip) for f in fs]


def scan(root=ROOT):
    hits = []
    for f in files(root):
        p = os.path.join(root, f)
        try:
            with open(p, encoding='utf-8') as fh:
                lines = fh.read().splitlines()
        except (UnicodeDecodeError, OSError):
            continue
        for i, line in enumerate(lines, 1):
            for name, rx in PATTERNS:
                if rx.search(line):
                    hits.append((f, i, name))
    return hits


if __name__ == '__main__':
    hits = scan(sys.argv[1] if len(sys.argv) > 1 else ROOT)
    for f, i, name in hits:
        print(f'{f}:{i} 疑似{name}')
    print('沒有發現像金鑰的字串' if not hits else f'發現 {len(hits)} 處，請移除後再 commit')
    sys.exit(1 if hits else 0)
