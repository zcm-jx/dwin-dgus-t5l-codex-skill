"""Lossless metadata cleanup, actual big-header regression and strict ICL corruption tests."""
import hashlib
import io
import json
from pathlib import Path
import struct
import tempfile
import unittest

import os
from PIL import Image
import icl_tool as tool

_sample_env = os.environ.get('DGUS_SAMPLE_ICL', '').strip()
REAL = Path(_sample_env) if _sample_env else Path('__nonexistent_sample__.icl')


def segment(marker,payload):return bytes([255,marker])+(len(payload)+2).to_bytes(2,'big')+payload
def pixels(data):
    with Image.open(io.BytesIO(data)) as image:image.load();return image.mode,image.size,image.tobytes()
def standard(data):
    layout=tool._jpeg_layout(data,allow_zero_sos_padding=True);s=layout['segments'][-1];length=layout['standard_sos_length']
    return data[:s['length_offset']]+length.to_bytes(2,'big')+s['payload'][:length-2]+data[s['end']:layout['eoi_end']]
def entropy(data):
    layout=tool._jpeg_layout(data,allow_zero_sos_padding=True)
    return data[layout['header_length']:layout['eoi_end']]
def jpeg():
    image=Image.new('RGB',(63,37));image.putdata([((i*19)%256,(i*7)%256,(i*31)%256)for i in range(63*37)])
    buffer=io.BytesIO();image.save(buffer,format='JPEG',quality=88,subsampling=0);return buffer.getvalue()
def big_header(base):
    exif=Image.Exif();exif[271]='Regression camera';value=exif.tobytes();value+=b'\0'*(5068-len(value))
    icc=b'ICC_PROFILE\0\x01\x01'+b'X'*(3158-14)
    return base[:2]+segment(0xE1,value)+segment(0xE2,icc)+base[2:]


class MetadataTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        parent=Path(__file__).parents[2]/'work/icl-lossless-metadata-20261023/tests';parent.mkdir(parents=True,exist_ok=True)
        cls.work=Path(tempfile.mkdtemp(prefix='metadata-',dir=parent));cls.base=jpeg()
        cls.real_sha=hashlib.sha256(REAL.read_bytes()).hexdigest() if REAL.exists() else None
    @classmethod
    def tearDownClass(cls):
        if cls.real_sha:assert cls.real_sha==hashlib.sha256(REAL.read_bytes()).hexdigest()
        print('Metadata regression artifacts:',ascii(str(cls.work)))
    def setUp(self):self.folder=self.work/self._testMethodName;self.folder.mkdir()
    def pack(self,data=None):
        source=self.folder/'000.jpg';source.write_bytes(self.base if data is None else data)
        output=self.folder/'16.icl';report=tool._pack(self.folder,output,None,None,0)
        return source,output,report
    def assert_lossless(self,before,after):
        self.assertEqual(entropy(before),entropy(after));self.assertEqual(pixels(standard(before)),pixels(standard(after)))
    def repair_crc(self,data):
        data=bytearray(data);struct.pack_into('>I',data,8,len(data)-8);struct.pack_into('<H',data,6,tool._crc16_ansi(data[8:]));return bytes(data)

    def test_01_large_exif_icc_without_reencoding(self):
        source=big_header(self.base);cleaned,report=tool.clean_jpeg_for_icl(source)
        self.assertEqual(cleaned,self.base);self.assert_lossless(source,cleaned)
        self.assertEqual([r['bytes']for r in report['removed_segments']],[5072,3162]);self.assertFalse(report['reencoded'])

    def test_02_xmp_com_unknown_app_and_fake_markers(self):
        data=self.base[:2]+segment(0xE1,b'http://ns.adobe.com/xap/1.0/\0PRIVATE XMP \xff\xda \xff\xd9')+segment(0xFE,b'PRIVATE COMMENT')+segment(0xED,b'PRIVATE PHOTOSHOP')+self.base[2:]
        cleaned,report=tool.clean_jpeg_for_icl(data);self.assertEqual(cleaned,self.base);self.assert_lossless(data,cleaned)
        self.assertEqual(len(report['removed_segments']),3);self.assertNotIn(b'PRIVATE',cleaned)

    def test_03_jfif_thumbnail_removed_not_color_hint(self):
        first=tool._header_segments(self.base)[0];self.assertEqual(first['marker'],0xE0)
        payload=first['payload'][:12]+b'\x01\x01'+b'\x11\x22\x33'
        data=self.base[:2]+segment(0xE0,payload)+self.base[first['end']:]
        cleaned,report=tool.clean_jpeg_for_icl(data);self.assertEqual(cleaned,self.base);self.assert_lossless(data,cleaned)
        self.assertEqual(report['removed_segments'][0]['kind'],'JFIF thumbnail')

    def test_04_adobe_color_transform_preserved(self):
        hint=segment(0xEE,b'Adobe\0d\0\0\0\0\x01')
        data=self.base[:2]+hint+segment(0xEF,b'PRIVATE')+self.base[2:]
        cleaned,_=tool.clean_jpeg_for_icl(data);self.assertIn(hint,cleaned);self.assertNotIn(b'PRIVATE',cleaned);self.assert_lossless(data,cleaned)

    def test_05_appended_data_removed_at_actual_eoi(self):
        data=self.base+b'PRIVATE TRAILER \xff\xd9\0\0';cleaned,report=tool.clean_jpeg_for_icl(data)
        self.assertEqual(cleaned,self.base);self.assertEqual(report['removed_trailing_bytes'],len(data)-len(self.base))

    def test_06_metadata_removed_before_packed_header_limit(self):
        data=self.base[:2]+b''.join(segment(0xE2,b'ICC_PROFILE\0'+bytes([i,3])+b'x'*60000)for i in (1,2,3))+self.base[2:]
        source,output,report=self.pack(data);info,warnings=tool._parse_icl(output.read_bytes())
        self.assertFalse(warnings);self.assertLess(info['entries'][0]['header_length'],1024)
        self.assertGreater(report['metadata_cleanup'][0]['source_header_length'],0x8000)
        self.assertEqual(source.read_bytes(),data)

    def test_07_all_four_alignment_remainders(self):
        seen=set()
        for n in range(1,5):
            counts=bytearray(16);counts[2]=n
            data=self.base[:2]+segment(0xC4,b'\x03'+counts+bytes(range(n)))+self.base[2:]
            cleaned,_=tool.clean_jpeg_for_icl(data);_,end,length=tool._find_sos(cleaned);seen.add((-(10+end))%4)
            aligned,new_length=tool._align_jpeg_header(cleaned)
            self.assertEqual((10+new_length)%4,0);self.assert_lossless(data,aligned)
        self.assertEqual(seen,{0,1,2,3})

    def test_08_sparse_ids_manifest_and_crc(self):
        (self.folder/'000.jpg').write_bytes(big_header(self.base));(self.folder/'005.jpg').write_bytes(self.base)
        manifest=self.folder/'manifest.json';manifest.write_text(json.dumps({'max_id':17}))
        output=self.folder/'16.icl';tool._pack(self.folder,output,manifest,None,0);data=output.read_bytes();info,warnings=tool._parse_icl(data)
        self.assertFalse(warnings);self.assertEqual(info['max_id'],17);self.assertEqual([e['icon_id']for e in info['entries']],[0,5]);self.assertTrue(info['crc']['ok'])
        self.assertEqual(int.from_bytes(data[8:12],'big'),len(data)-8)
        for e in info['entries']:
            self.assertEqual(e['offset']%4,0);self.assertEqual((10+e['header_length'])%4,0);self.assertEqual(e['payload_size']%4,0);self.assertGreaterEqual(e['padding_bytes'],8)

    def test_09_real_id5_8858_to_626_and_pixel_identity(self):
        if not REAL.exists():self.skipTest('User-supplied diagnostic fixture absent')
        original=REAL.read_bytes();info,_=tool._parse_icl(original);entry=next(e for e in info['entries']if e['icon_id']==5)
        data=original[entry['offset']+10:entry['offset']+10+entry['eoi_offset']+2]
        self.assertEqual(entry['header_length'],8858)
        source=self.folder/'005.jpg';source.write_bytes(data);output=self.folder/'16.icl';result=tool._pack(self.folder,output,None,88,0)
        packed=output.read_bytes();new,warnings=tool._parse_icl(packed);e=new['entries'][0]
        self.assertFalse(warnings);self.assertEqual(e['header_length'],626);self.assertEqual(e['icon_id'],5)
        self.assertEqual([r['bytes']for r in result['metadata_cleanup'][0]['removed_segments']],[5072,3162])
        self.assert_lossless(data,packed[e['offset']+10:e['offset']+10+e['eoi_offset']+2])

    def test_10_raw_source_unchanged(self):
        data=big_header(self.base);source,output,_=self.pack(data);self.assertEqual(source.read_bytes(),data)

    def test_11_non_jpeg_and_progressive_rejected(self):
        with self.assertRaises(tool.IclError):tool.clean_jpeg_for_icl(b'not JPEG')
        out=io.BytesIO();Image.new('RGB',(16,16)).save(out,format='JPEG',progressive=True)
        with self.assertRaises(tool.IclError):tool.clean_jpeg_for_icl(out.getvalue())

    def test_12_invalid_metadata_length_rejected(self):
        with self.assertRaises(tool.IclError):tool.clean_jpeg_for_icl(self.base[:2]+b'\xff\xe1\xff\xff'+self.base[2:])

    def test_13_invalid_sos_length_or_padding_rejected(self):
        data,_=tool._align_jpeg_header(self.base);start,end,length=tool._find_sos(data)
        bad=bytearray(data);bad[start+2:start+4]=b'\xff\xff'
        with self.assertRaises(tool.IclError):tool.clean_jpeg_for_icl(bytes(bad))
        normal=self.base;start,end,length=tool._find_sos(normal);bad=bytearray(normal);bad[start+2:start+4]=(length+1).to_bytes(2,'big');bad[end:end]=b'\x02'
        with self.assertRaises(tool.IclError):tool.clean_jpeg_for_icl(bytes(bad))

    def test_14_legacy_zero_sos_padding_normalized(self):
        data,_=tool._align_jpeg_header(self.base);start,end,length=tool._find_sos(data)
        # Force one known legacy extension byte even if the original aligns.
        normal=standard(data);start,end,length=tool._find_sos(normal);source=normal[:start+2]+(length+1).to_bytes(2,'big')+normal[start+4:end]+b'\0'+normal[end:]
        cleaned,report=tool.clean_jpeg_for_icl(source);self.assertEqual(cleaned,normal);self.assertEqual(report['restored_sos_padding'],1)

    def test_15_corrupt_magic_and_type(self):
        _,output,_=self.pack();data=bytearray(output.read_bytes());data[0]^=1
        with self.assertRaises(tool.IclError):tool._parse_icl(data)
        data=bytearray(output.read_bytes());data[12]=5
        with self.assertRaises(tool.IclError):tool._parse_icl(self.repair_crc(data))

    def test_16_corrupt_crc_and_data_length(self):
        _,output,_=self.pack();data=bytearray(output.read_bytes());data[6]^=1
        with self.assertRaises(tool.IclError):tool._parse_icl(data)
        data=bytearray(output.read_bytes());data[11]^=1
        with self.assertRaises(tool.IclError):tool._parse_icl(data)

    def test_17_bad_pointer_and_bounds(self):
        _,output,_=self.pack();data=bytearray(output.read_bytes())
        for pointer in (16,21,len(data)+4):
            bad=bytearray(data);struct.pack_into('>I',bad,16,pointer)
            with self.subTest(pointer=pointer),self.assertRaises(tool.IclError):tool._parse_icl(self.repair_crc(bad))

    def test_18_descriptor_size_or_header_mismatch(self):
        _,output,_=self.pack();data=output.read_bytes();info,_=tool._parse_icl(data);e=info['entries'][0];offset=e['offset']
        for field,new in [(0,e['width']+1),(4,e['header_length']+4)]:
            bad=bytearray(data);struct.pack_into('>H',bad,offset+field,new)
            with self.subTest(field=field),self.assertRaises(tool.IclError):tool._parse_icl(self.repair_crc(bad))

    def test_19_tail_nonzero_or_less_than_eight(self):
        _,output,_=self.pack();data=bytearray(output.read_bytes());data[-1]=1
        with self.assertRaises(tool.IclError):tool._parse_icl(self.repair_crc(data))
        data=bytearray(output.read_bytes());info,_=tool._parse_icl(data);e=info['entries'][0];data=data[:-4];struct.pack_into('>I',data,e['offset']+6,e['payload_size']-4)
        with self.assertRaises(tool.IclError):tool._parse_icl(self.repair_crc(data))

    def test_20_check_advisory_is_not_false_structural_failure(self):
        if not REAL.exists():self.skipTest('User fixture absent')
        result=tool._check(REAL,False,False,False)
        self.assertTrue(result['valid']);self.assertTrue(result['advisories']);self.assertFalse(result['hardware_compatibility_verified'])

    def test_21_grayscale_preserves_compressed_scan(self):
        buffer=io.BytesIO();Image.new('L',(17,13),142).save(buffer,format='JPEG');base=buffer.getvalue()
        data=base[:2]+segment(0xFE,b'PRIVATE')+base[2:];cleaned,_=tool.clean_jpeg_for_icl(data)
        self.assertEqual(cleaned,base);self.assert_lossless(data,cleaned)

    def test_22_duplicate_pointer_rejected(self):
        (self.folder/'000.jpg').write_bytes(self.base);(self.folder/'001.jpg').write_bytes(self.base);output=self.folder/'16.icl'
        tool._pack(self.folder,output,None,None,0);data=bytearray(output.read_bytes());data[20:24]=data[16:20]
        with self.assertRaises(tool.IclError):tool._parse_icl(self.repair_crc(data))

if __name__=='__main__':unittest.main(verbosity=2)
