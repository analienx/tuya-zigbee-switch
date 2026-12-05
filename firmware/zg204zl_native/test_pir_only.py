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
import flash_zg204 as auto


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


    def test_jedec_capacity_drives_factory_address(self):
        for capacity, raw, address in [(0x80000, bytes.fromhex('c86013'), 0x76000),
                                       (0x100000, bytes.fromhex('c86014'), 0xff000)]:
            self.assertEqual(pir.flash_geometry(raw, raw), (capacity, address))
        for first, second in [(b'\xff'*3,b'\xff'*3), (b'\0'*3,b'\0'*3),
                              (b'\xc8\x60\x14',b'\xc8\x60\x13'),
                              (b'\xc8\x60\x15',b'\xc8\x60\x15'),
                              (b'\xc8\x60',b'\xc8\x60')]:
            with self.subTest(first=first,second=second), self.assertRaises(ValueError):
                pir.flash_geometry(first,second)

    def test_exact_factory_encoding_and_reject_wrong_sensor(self):
        # Synthetic address, not deployment data.
        target='0xa4c1381122334455'
        eui=bytes.fromhex(target[2:])
        split=eui[:6][::-1]+eui[6:][::-1]
        self.assertEqual(pir.match_factory_ieee(split,target),'telink-mac6-suffix2-le')
        self.assertEqual(pir.match_factory_ieee(eui[::-1],target),'eui64-le')
        for raw in (b'\xff'*8,b'\0'*8,split[:-1],bytes([split[0]^1])+split[1:]):
            with self.subTest(raw=raw),self.assertRaises(ValueError):
                pir.match_factory_ieee(raw,target)

    def test_jedec_read_has_only_read_opcode_and_restores_spi(self):
        from unittest.mock import Mock, call
        m=Mock()
        m.rd_sws_wr_addr_usbcom.return_value=True
        m.sws_read_data.return_value=[0xc8,0x60,0x14]
        s=object()
        self.assertEqual(pir.read_jedec(m,s),bytes.fromhex('c86014'))
        self.assertEqual(m.rd_sws_wr_addr_usbcom.call_args_list,[
            call(s,0xb3,b'\x80'),call(s,0x0d,b'\0'),call(s,0x0c,b'\x9f\0'),
            call(s,0x0d,b'\x0a'),call(s,0x0d,b'\x01'),call(s,0xb3,b'\0')])
        m.sws_read_data.return_value=None
        with self.assertRaises(RuntimeError):
            pir.read_jedec(m,s)
        self.assertEqual(m.rd_sws_wr_addr_usbcom.call_args_list[-2:],
                         [call(s,0x0d,b'\x01'),call(s,0xb3,b'\0')])

    def test_identity_probe_hook_preserves_geometry_and_exact_identity(self):
        with tempfile.TemporaryDirectory() as tmp:
            root=Path(tmp)
            data={0:header(0x1286,0x0203,0x20013001,0x20084),
                  0x20000:b'\xff'*32,0x40000:b'\xff'*32}
            reads=[]
            def readback(port,path,reader,receipt,report,*,address=0,size=0):
                reads.append((address,size))
                path.write_bytes(data[address])
            metadata={'identitySha256':'b'*64,'flashCapacity':0x100000,
                      'identityAddress':0xff000,'flashJedec':'c86014',
                      'targetIeee':'a4c1381122334455','identityEncoding':'telink-mac6-suffix2-le'}
            def identity(port,reader,output,receipt,report):
                self.assertEqual(receipt['haltChecks'][-1]['cpuControls'],[5,5])
                return dict(metadata)
            with patch.object(lux.swire,'await_cpu_halted',return_value={'divider':104,'cpuControls':[5,5]}),\
                 patch.object(lux,'readback',side_effect=readback):
                receipt=lux.preflight_without_backup('COM3',Path('reader'),root,lambda *_:None,10,
                           header_validator=pir.require_pir_header,identity_probe=identity)
            self.assertEqual(reads,[(0,32),(0x20000,32),(0x40000,32)])
            self.assertEqual(receipt['identityAddress'],0xff000)
            self.assertEqual(receipt['targetIeee'],metadata['targetIeee'])
            lux.check_recorded_identity(identity,'COM3',Path('reader'),root/'identity-after.bin',receipt,lambda *_:None)
            metadata['identitySha256']='a'*64
            with self.assertRaises(RuntimeError):
                lux.check_recorded_identity(identity,'COM3',Path('reader'),root/'identity-after.bin',receipt,lambda *_:None)


    def test_auto_native_board_and_forward_version(self):
        for kind, version, board in [(0x0232,0x01483001,'ZG-204ZL'),
                                      (0x0232,0x01573001,'ZG-204ZL'),
                                      (0x0240,0x01413001,'ZG-204Z'),
                                      (0x0240,0x01593001,'ZG-204Z')]:
            self.assertEqual(auto.choose_board(header(0x1141,kind,version,128900),
                                               {},{}),(board,None))
        for kind, version in [(0x0240,0x01603001),(0x0232,0x01593002),(0x5555,0x01593001)]:
            with self.assertRaises(ValueError):
                auto.validate_source(header(0x1141,kind,version,128900))

    def test_auto_shared_stock_needs_verified_board_identity(self):
        h=header(0x1286,0x0203,0x20013001,0x20084)
        target='a4c1381122334455'
        inventory={target:{'board':'ZG-204Z','name':'PIR'}}
        receipt={'identityCandidates':[target,'554433221138c1a4']}
        self.assertEqual(auto.choose_board(h,receipt,inventory),('ZG-204Z',inventory[target]))
        with self.assertRaises(ValueError):
            auto.choose_board(h,receipt,{})
        with self.assertRaises(ValueError):
            auto.choose_board(h,receipt,{},stock_board='ZG-204Z')
        self.assertEqual(auto.choose_board(h,{'targetIeee':target},{},stock_board='ZG-204Z'),
                         ('ZG-204Z',None))
        with self.assertRaises(ValueError):
            auto.choose_board(header(0x1141,0x0232,0x01593001,128900),receipt,inventory)
        with self.assertRaises(ValueError):
            auto.choose_board(h,receipt,inventory,stock_board='ZG-204ZL')
        with self.assertRaises(ValueError):
            auto.choose_board(h,receipt,{**inventory,'554433221138c1a4':{'board':'ZG-204ZL','name':'Other'}})


    def test_auto_stock_revision_and_size_do_not_determine_board(self):
        target='a4c1381122334455'
        receipt={'identityCandidates':[target]}
        for version in (0x10013001,0x20013001,0x30023001):
            for size in (0x20024,0x20084,0x200e4,0x20000,120000):
                for board in ('ZG-204Z','ZG-204ZL'):
                    h=header(0x1286,0x0203,version,size)
                    entry={'board':board,'name':'Sensor'}
                    self.assertEqual(auto.choose_board(h,receipt,{target:entry}),(board,entry))
                    with self.assertRaises(ValueError):
                        auto.choose_board(h,receipt,{})
        for kind,version,size in ((0x0203,0x10013002,0x20024),
                                  (0x0203,0xffff3001,0x20024),
                                  (0x0203,0x10013001,0x20101),
                                  (0x0204,0x10013001,0x20024)):
            with self.assertRaises(ValueError):
                auto.validate_source(header(0x1286,kind,version,size))


    def test_live_inventory_matches_factory_ieee_and_exact_fingerprint(self):
        target='a4c1381122334455'
        device={'ieee_address':'0x'+target,'type':'EndDevice','interview_state':'SUCCESSFUL',
                'model_id':'TS0601','manufacturer':'_TZE200_3towulqd','friendly_name':'Sensor'}
        self.assertEqual(auto.resolve_inventory([device],[target]),{
            target:{'board':'ZG-204ZL','name':'Sensor'}})
        for changes in ({'manufacturer':'_TZE200_unknown'},
                        {'type':'Router'},{'interview_state':'PENDING'},
                        {'model_id':'ZG-204ZV'},{'ieee_address':'0x1122334455667788'}):
            with self.assertRaises(ValueError):
                auto.resolve_inventory([{**device,**changes}],[target])
        with self.assertRaises(ValueError):
            auto.resolve_inventory([device,dict(device)],[target])
        for model, board in [('ZG-204Z-z','ZG-204Z'),('ZG-204ZL-z','ZG-204ZL')]:
            self.assertEqual(auto.resolve_inventory([{**device,'model_id':model}],[target])[target]['board'],board)


if __name__=='__main__':
    unittest.main()
