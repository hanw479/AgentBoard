"""Accept only bounded, browser-rendered PNG thumbnails. Keep originals out of the DB."""
import base64
import struct
import zlib

PNG = b"\x89PNG\r\n\x1a\n"


def decode(value):
    if not isinstance(value, str) or len(value)>480000:
        raise ValueError("头像数据无效")
    try:
        raw = base64.b64decode(value,validate=True)
        if not raw.startswith(PNG):
            raise ValueError
        offset, compressed, depth = 8, bytearray(), 0
        while offset+12<=len(raw):
            size,kind = struct.unpack_from(">I4s",raw,offset)
            end = offset+8+size
            chunk = raw[offset+8:end]
            if end+4>len(raw) or zlib.crc32(kind+chunk)!=struct.unpack_from(">I",raw,end)[0]:
                raise ValueError
            if offset==8:
                w,h,bits,color,comp,filtering,interlace=struct.unpack(">IIBBBBB",chunk)
                if (kind,w,h,bits,comp,filtering,interlace)!=(b"IHDR",256,256,8,0,0,0) or color not in (2,6):
                    raise ValueError
                depth = 4 if color==6 else 3
            elif kind==b"IDAT":
                compressed.extend(chunk)
            elif kind==b"IEND" and not size and end+4==len(raw):
                n = (256*depth+1)*256
                decoder = zlib.decompressobj()
                pixels = decoder.decompress(compressed,n+1)
                if decoder.eof and not decoder.unused_data and len(pixels)==n:
                    return raw
                raise ValueError
            elif kind not in (b"sRGB",b"gAMA",b"pHYs",b"cHRM"):
                raise ValueError
            offset = end+4
    except (ValueError,struct.error,zlib.error):
        pass
    raise ValueError("头像格式无效，请重新选择图片")

