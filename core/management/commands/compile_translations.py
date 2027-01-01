"""
Pure-Python management command to compile all locale/<lang>/LC_MESSAGES/django.po
files into binary GNU gettext django.mo files without requiring external msgfmt/gettext binaries.
"""
import array
import ast
import os
import struct
from pathlib import Path
from django.conf import settings
from django.core.management.base import BaseCommand


def _unescape_po(s: str) -> str:
    return ast.literal_eval(f'"{s}"')


def parse_po(po_path: Path) -> dict[str, str]:
    messages: dict[str, str] = {}
    msgid: list[str] = []
    msgstr: list[str] = []
    state = None

    def flush():
        if msgid or msgstr:
            key = ''.join(msgid)
            val = ''.join(msgstr)
            if key == '' or val != '':
                messages[key] = val

    with po_path.open('r', encoding='utf-8') as f:
        for raw_line in f:
            line = raw_line.strip()
            if not line or line.startswith('#'):
                continue
            if line.startswith('msgid "') and line.endswith('"'):
                if state == 'msgstr':
                    flush()
                    msgid, msgstr = [], []
                state = 'msgid'
                msgid.append(_unescape_po(line[7:-1]))
            elif line.startswith('msgstr "') and line.endswith('"'):
                state = 'msgstr'
                msgstr.append(_unescape_po(line[8:-1]))
            elif line.startswith('"') and line.endswith('"'):
                piece = _unescape_po(line[1:-1])
                if state == 'msgid':
                    msgid.append(piece)
                elif state == 'msgstr':
                    msgstr.append(piece)
        flush()

    return messages


def write_mo(messages: dict[str, str], mo_path: Path) -> None:
    keys = sorted(messages.keys())
    offsets = []
    ids = b''
    strs = b''

    for k in keys:
        k_b = k.encode('utf-8')
        v_b = messages[k].encode('utf-8')
        offsets.append((len(ids), len(k_b), len(strs), len(v_b)))
        ids += k_b + b'\x00'
        strs += v_b + b'\x00'

    keystart = 7 * 4 + 16 * len(keys)
    valuestart = keystart + len(ids)

    koffsets = []
    voffsets = []
    for o1, l1, o2, l2 in offsets:
        koffsets += [l1, o1 + keystart]
        voffsets += [l2, o2 + valuestart]

    output = struct.pack(
        'Iiiiiii',
        0x950412de,       # Magic number (little-endian)
        0,                # Format revision
        len(keys),        # Number of strings
        7 * 4,            # Start of original strings table
        7 * 4 + len(keys) * 8,  # Start of translated strings table
        0,                # Size of hashing table
        0,                # Offset of hashing table
    )
    output += array.array('i', koffsets).tobytes()
    output += array.array('i', voffsets).tobytes()
    output += ids + strs

    mo_path.parent.mkdir(parents=True, exist_ok=True)
    mo_path.write_bytes(output)


class Command(BaseCommand):
    help = 'Compiles .po files in LOCALE_PATHS to binary .mo files (pure Python, no msgfmt required).'

    def handle(self, *args, **options):
        compiled = 0
        for locale_dir in getattr(settings, 'LOCALE_PATHS', []):
            base = Path(locale_dir)
            if not base.exists():
                continue
            for po_file in base.rglob('*.po'):
                msgs = parse_po(po_file)
                mo_file = po_file.with_suffix('.mo')
                write_mo(msgs, mo_file)
                compiled += 1
                self.stdout.write(self.style.SUCCESS(f'Compiled {po_file} -> {mo_file} ({len(msgs) - 1} entries)'))
        if compiled == 0:
            self.stdout.write(self.style.WARNING('No .po files found.'))
