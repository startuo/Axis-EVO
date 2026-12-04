"""Image metadata and bounded media container headers. No audio or video decoding."""

from io import BytesIO
import math
import struct

from .agent_workspace import fail


def _uint(data):
    return int.from_bytes(data, 'big')


def _wave(raw):
    if raw[:4] != b'RIFF' or raw[8:12] != b'WAVE':
        raise ValueError('WAVE signature')
    offset = 12
    rate = bytes_per_second = channels = data_bytes = None
    while offset + 8 <= len(raw):
        name, size = struct.unpack_from('<4sI', raw, offset)
        offset += 8
        if offset + size > len(raw):
            raise ValueError('WAVE chunk size')
        if name == b'fmt ' and size >= 16:
            _, channels, rate, bytes_per_second = struct.unpack_from('<HHII', raw, offset)
        elif name == b'data':
            data_bytes = size
        if bytes_per_second and data_bytes is not None:
            return {'sampleRateHz':rate,'channels':channels,'durationSeconds':data_bytes/bytes_per_second}
        offset += size + (size & 1)
    raise ValueError('WAVE metadata')


def _mp3(raw):
    start = 0
    if raw[:3] == b'ID3' and len(raw) >= 10 and all(part < 128 for part in raw[6:10]):
        start = 10 + sum(part << (7*(3-index)) for index,part in enumerate(raw[6:10]))
        if raw[5] & 16:
            start += 10
    for offset in range(start, min(len(raw)-3,start+65536)):
        header = _uint(raw[offset:offset+4])
        version, layer = (header >> 19) & 3, (header >> 17) & 3
        bitrate_index, sample_index = (header >> 12) & 15, (header >> 10) & 3
        if header >> 21 != 2047 or version == 1 or layer != 1 or not 1 <= bitrate_index <= 14 or sample_index == 3:
            continue
        rate = (44100,48000,32000)[sample_index] // {3:1,2:2,0:4}[version]
        rates = ((32,40,48,56,64,80,96,112,128,160,192,224,256,320) if version == 3 else
                 (8,16,24,32,40,48,56,64,80,96,112,128,144,160))
        bitrate = rates[bitrate_index-1]
        size = (144000 if version==3 else 72000)*bitrate//rate + ((header >> 9) & 1)
        following = offset+size
        if following>len(raw) or following+4<=len(raw) and raw[following:following+3] != b'TAG' and (
                _uint(raw[following:following+4]) & 0xfffe0c00 != header & 0xfffe0c00):
            continue
        channels = 1 if (header >> 6) & 3 == 3 else 2
        side_info = ((17 if channels==1 else 32) if version==3 else (9 if channels==1 else 17))
        xing = offset + 4 + (0 if header & (1 << 16) else 2) + side_info
        frames = 0
        if xing+12 <= following and raw[xing:xing+4] in (b'Xing', b'Info') and _uint(raw[xing+4:xing+8]) & 1:
            frames = _uint(raw[xing+8:xing+12])
        vbri = offset + 36
        if not frames and vbri+18 <= following and raw[vbri:vbri+4] == b'VBRI':
            frames = _uint(raw[vbri+14:vbri+18])
        duration = frames*(1152 if version==3 else 576)/rate if frames else (len(raw)-offset)*8/(bitrate*1000)
        return {'sampleRateHz':rate,'channels':channels,'durationSeconds':duration,'durationEstimated':True}
    raise ValueError('MPEG Layer III header')


def _mp4_boxes(raw, start, end):
    while start+8 <= end:
        size, tag = struct.unpack_from('>I4s',raw,start)
        header = 8
        if size == 1:
            size = _uint(raw[start+8:start+16])
            header = 16
        elif size == 0:
            size = end-start
        if size < header or start+size > end:
            raise ValueError('ISO BMFF box bounds')
        yield tag,start+header,start+size
        start += size


def _mp4(raw):
    if raw[4:8] != b'ftyp':
        raise ValueError('ISO BMFF signature')
    properties = {}
    for tag, start, end in _mp4_boxes(raw, 0, len(raw)):
        if tag != b'moov':
            continue
        for box, offset, limit in _mp4_boxes(raw,start,end):
            if box == b'mvhd' and limit-offset >= 20:
                version = raw[offset]
                if version in (0,1):
                    at = offset + (20 if version else 12)
                    size = 8 if version else 4
                    if at+4+size <= limit:
                        scale = _uint(raw[at:at+4])
                        duration = _uint(raw[at+4:at+4+size])
                        if scale and duration != (1 << size*8)-1:
                            properties['durationSeconds'] = duration/scale
            if box == b'trak':
                for track, at, stop in _mp4_boxes(raw,offset,limit):
                    if track == b'tkhd' and stop-at >= (96 if raw[at] else 84):
                        width, height = (_uint(raw[stop-8:stop-4]) >> 16, _uint(raw[stop-4:stop]) >> 16)
                        if width and height and width*height > properties.get('width',0)*properties.get('height',0):
                            properties.update(width=width,height=height)
    return properties


def _vint(raw, offset, limit, *, identifier=False):
    if offset >= limit or not raw[offset]:
        raise ValueError('EBML integer')
    size = 9-raw[offset].bit_length()
    if offset+size > limit or identifier and size > 4:
        raise ValueError('EBML integer width')
    value = _uint(raw[offset:offset+size])
    if identifier:
        return value,offset+size
    marker = 1 << (7*size)
    return (None if value==2*marker-1 else value-marker),offset+size


def _mkv(raw):
    if raw[:4] != b'\x1a\x45\xdf\xa3':
        raise ValueError('EBML signature')
    properties, clock = {}, 1_000_000
    duration = None
    stack = [(0,len(raw))]
    containers = {0x18538067,0x1549A966,0x1654AE6B,0xAE,0xE0,0xE1}
    fields = {0xB0:'width',0xBA:'height',0x9F:'channels'}
    examined = 0
    while stack and examined < 8_192:
        offset, limit = stack.pop()
        while offset < limit and examined < 8_192:
            examined += 1
            tag, at = _vint(raw,offset,limit,identifier=True)
            size, at = _vint(raw,at,limit)
            stop = limit if size is None else at+size
            if stop > limit or size is None and tag not in (0x18538067,0x1F43B675):
                raise ValueError('EBML element bounds')
            if tag in containers and at < stop:
                stack.append((at,stop))
            elif tag in fields and size is not None and 1 <= size <= 8:
                properties.setdefault(fields[tag],_uint(raw[at:stop]))
            elif tag == 0x2AD7B1 and size is not None and 1 <= size <= 8:
                clock = _uint(raw[at:stop])
            elif tag in (0x4489,0xB5) and size in (4,8):
                value = struct.unpack('>f' if size==4 else '>d',raw[at:stop])[0]
                if math.isfinite(value) and 0 < value < 1e15:
                    if tag == 0x4489:
                        duration = value
                    else:
                        properties.setdefault('sampleRateHz', round(value))
            offset = stop
    if duration is not None and 0 < clock <= 1_000_000_000:
        properties['durationSeconds'] = duration*clock/1e9
    return properties


def media_preview(raw, extension):
    if extension in ('.bmp','.tif','.tiff'):
        from PIL import Image
        expected = 'BMP' if extension=='.bmp' else 'TIFF'
        with Image.open(BytesIO(raw), formats=[expected]) as image:
            if image.width*image.height > 50_000_000:
                fail('DOCUMENT_EXPANSION_LIMIT', '图像像素数超过预览上限。', 413)
            properties = {'width':image.width,'height':image.height,'colorMode':image.mode}
            dpi = image.info.get('dpi')
            if isinstance(dpi,tuple) and len(dpi)==2:
                values = [float(value) for value in dpi]
                if all(math.isfinite(value) and value>0 for value in values):
                    properties['dpi'] = values
    else:
        parser = {'.wav':_wave,'.mp3':_mp3,'.mp4':_mp4,'.mkv':_mkv}[extension]
        properties = parser(raw)
    if 'durationSeconds' in properties:
        properties['durationSeconds'] = round(properties['durationSeconds'],3)
    return {'kind':'media','properties':properties}
