"""Dump a PNG's chunks: bit depth, colour type, and any embedded colour profile.

If Photoshop saved the paint with a non-sRGB iCCP (Adobe RGB, ProPhoto, Display
P3), the byte values are in THAT space and everything reading them as sRGB gets a
different colour - which is exactly what a "typed hex" mismatch looks like.
"""
import json
import struct
import sys
import zlib


def chunks(path):
    out = []
    with open(path, "rb") as f:
        data = f.read()
    if data[:8] != b'\x89PNG\r\n\x1a\n':
        return None, data
    pos = 8
    while pos + 8 <= len(data):
        ln = struct.unpack(">I", data[pos:pos + 4])[0]
        typ = data[pos + 4:pos + 8].decode('latin-1')
        body = data[pos + 8:pos + 8 + ln]
        out.append((typ, ln, body))
        if typ == 'IEND':
            break
        pos += 12 + ln
    return out, data


def profile_info(body):
    if len(body) < 2:
        return None
    name_end = body.find(b'\x00')
    name = body[:name_end].decode('latin-1', 'replace') if name_end > 0 else '?'
    try:
        raw = zlib.decompress(body[name_end + 1 if name_end > 0 else 1:])
    except Exception:
        raw = b''
    # ICC 'desc' tag is the human-readable name
    desc = None
    if len(raw) > 132:
        count = struct.unpack(">I", raw[128:132])[0]
        for i in range(count):
            off = 132 + i * 12
            if off + 12 > len(raw):
                break
            sig = raw[off:off + 4]
            toff, tlen = struct.unpack(">II", raw[off + 4:off + 12])
            if sig == b'desc' and toff + tlen <= len(raw):
                t = raw[toff:toff + tlen]
                if t[:4] == b'desc':
                    n = struct.unpack(">I", t[8:12])[0]
                    desc = t[12:12 + n].split(b'\x00')[0].decode('latin-1', 'replace')
                elif t[:4] == b'mluc':
                    try:
                        n = struct.unpack(">I", t[8:12])[0]
                        rec = 28 + 12 * (n - 1)
                        ln, off2 = struct.unpack(">II", t[rec:rec + 8])
                        desc = t[off2:off2 + ln].decode('utf-16-be', 'replace')
                    except Exception:
                        pass
    return {'profile_name_field': name, 'icc_desc': desc,
            'icc_bytes': len(raw),
            'icc_space_sig': raw[16:20].decode('latin-1', 'replace') if len(raw) > 20 else None}


def main(path):
    ch, data = chunks(path)
    info = {'path': path, 'file_bytes': len(data)}
    if ch is None:
        print(json.dumps(info | {'error': 'not a PNG'}))
        return
    info['chunks'] = [c[0] for c in ch]
    for typ, ln, body in ch:
        if typ == 'IHDR':
            w, h, depth, ctype, comp, filt, inter = struct.unpack(">IIBBBBB", body[:13])
            info['ihdr'] = {'w': w, 'h': h, 'bit_depth': depth,
                            'color_type': ctype, 'interlace': inter}
        elif typ in ('iCCP', 'sRGB', 'gAMA', 'cHRM'):
            info[typ] = profile_info(body) if typ == 'iCCP' else body.hex()
    info['has_iccp'] = any(c[0] == 'iCCP' for c in ch)
    info['has_srgb_chunk'] = any(c[0] == 'sRGB' for c in ch)
    print(json.dumps(info, indent=1))


if __name__ == "__main__":
    for p in sys.argv[1:]:
        main(p)
