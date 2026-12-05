"""PIR-only SWire gates; no hardware or serial port."""
import json
from pathlib import Path
import sys
import tempfile
import unittest
from unittest.mock import patch

sys.path.insert(0,str(Path(__file__).resolve().parents[2]/'helper_scripts'))
import flash_zg204z as pir
import flash_zg204zl as lux


def header(manufacturer, image_type, version, size):
    raw=bytearray(32)
    raw[2:6]=version.to_bytes(4,'little')
    raw[6:12]=b'\x5d\x02KNLT'
    raw[18:20]=manufacturer.to_bytes(2,'little')
    raw[20:22]=image_type.to_bytes(2,'little')
    raw[24:28]=size.to_bytes(4,'little')
    return bytes(raw)


class PirOnly(unittest.TestCase):
    def test_exact_stock_revision_admitted_only_for_pir(self):
        stock=header(0x1286,0x0203,0x20013001,0x20084)
        pir.require_pir_header(stock)
        with self.assertRaises(RuntimeError):
            lux.require_application_header(stock)

    def test_wrong_board_and_unrecognized_oversized_images_refused(self):
        for values in ((0x1286,0x0203,0x20013001,0x20085),
                       (0x1286,0x0203,0x20013001,0x200e4),
                       (0x1141,0x0232,0x01593001,130548),
                       (0x1141,0x0240,0x01593001,0x20001)):
            with self.subTest(values=values),self.assertRaises(ValueError):
                pir.require_pir_header(header(*values))
        pir.require_pir_header(header(0x1141,0x0240,0x01593001,120000))

    def test_no_backup_preflight_retains_alternate_slot_and_identity_reads(self):
        with tempfile.TemporaryDirectory() as tmp:
            root=Path(tmp)
            data={0:header(0x1286,0x0203,0x20013001,0x20084),
                  0x20000:b'\xff'*32,0x40000:b'\xff'*32,
                  lux.IDENTITY_ADDRESS:b'\x11\x22\x33\x44\x55\x66\x77\x88'}
            reads=[]
            def readback(port,path,reader,receipt,report,*,address=0,size=0):
                reads.append((address,size))
                path.write_bytes(data[address])
            with patch.object(lux.swire,'await_cpu_halted',return_value={'divider':26,'cpuControls':[5,5]}),\
                 patch.object(lux,'readback',side_effect=readback):
                lux.preflight_without_backup('COM3',Path('reader'),root,lambda *_:None,10,
                                             header_validator=pir.require_pir_header)
            self.assertEqual(reads,[(0,32),(0x20000,32),(0x40000,32),(lux.IDENTITY_ADDRESS,8)])
            self.assertFalse((root/'before.bin').exists())

    def test_pin_must_match_native_board_and_hosted_verification(self):
        with tempfile.TemporaryDirectory() as tmp:
            path=Path(tmp)/'pin.json'
            manifest=dict(board='ZG-204Z',model='ZG-204Z-z',manufacturer_code='0x1141',
                          image_type='0x0240',file_version='0x01593001',illuminance=False,
                          benchOnly=True,deployment='HARDWARE_UNQUALIFIED',sourceCommit='a'*40,
                          native=dict(file=pir.IMAGE,bytes=120000,sha256='b'*64))
            def write(verified=True):
                path.write_text(json.dumps({'hostedBuildVerified':verified,'manifest':manifest}))
            write()
            self.assertEqual(pir.read_pin(path)['v0159'].sha256,'b'*64)
            write(False)
            with self.assertRaises(ValueError):
                pir.read_pin(path)
            manifest['image_type']='0x0232'
            write()
            with self.assertRaises(ValueError):
                pir.read_pin(path)


if __name__=='__main__':
    unittest.main()
