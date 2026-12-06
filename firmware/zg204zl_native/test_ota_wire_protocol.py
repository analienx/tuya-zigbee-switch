"""Hosted parity of the exact old and new SDK encoders and decoders."""
import pathlib
import subprocess
import sys
import tempfile

import ota_wire_compact as compact
from sdk_release_overlay import function

RECEIVE = [
    'zcl_ota_imageNotifyPrc',
    'zcl_ota_queryNextImageRspPrc',
    'zcl_ota_imageBlockRspPrc',
    'zcl_ota_upgradeEndRspPrc',
    'zcl_ota_queryDeviceSpecificFileRspPrc',
]

STUB = r"""
#include <stdint.h>
#include <string.h>
#include <assert.h>
#include <stddef.h>
typedef uint8_t u8, status_t, addrExt_t[8];
typedef uint16_t u16;
typedef uint32_t u32;
#define _CODE_ZCL_
#define TRUE 1
#define ZCL_CLUSTER_OTA 0x19
#define ZCL_FRAME_CLIENT_SERVER_DIR 0
#define ZCL_STA_SUCCESS 0
#define ZCL_STA_FAILURE 1
#define ZCL_STA_MALFORMED_COMMAND 0x80
#define ZCL_STA_WAIT_FOR_DATA 0x97
#define ZCL_CMD_OTA_QUERY_NEXT_IMAGE_REQ 1
#define ZCL_CMD_OTA_IMAGE_BLOCK_REQ 3
#define ZCL_CMD_OTA_UPGRADE_END_REQ 6
#define IMAGE_FC_BITMASK_HARDWARE_VERSION_PRESENT 1
#define BLOCK_FC_BITMASK_NODE_IEEE_PRESENT 1
#define BLOCK_FC_BITMASK_MIN_PERIOD_PRESENT 2
#define IMAGE_NOTIFY_QUERT_JITTER_MFG 1
#define IMAGE_NOTIFY_QUERY_JITTER_MFG_TYPE 2
#define IMAGE_NOTIFY_QUERY_JITTER_MFG_TYPE_VER 3
#define EXT_ADDR_LEN 8
#define ZB_IEEE_ADDR_COPY(d,s) memcpy(d,s,8)
#define LO_UINT16(v) ((u8)(v))
#define HI_UINT16(v) ((u8)((v)>>8))
#define U32_BYTE0(v) ((u8)(v))
#define U32_BYTE1(v) ((u8)((v)>>8))
#define U32_BYTE2(v) ((u8)((v)>>16))
#define U32_BYTE3(v) ((u8)((v)>>24))
#define BUILD_U16(a,b) ((u16)((u16)(a) | ((u16)(b)<<8)))
#define BUILD_U32(a,b,c,d) ((u32)(a)|((u32)(b)<<8)|((u32)(c)<<16)|((u32)(d)<<24))
typedef struct {int unused;} epInfo_t;
typedef struct {int unused;} addrInfo_t;
typedef struct {
    u8 *pData;
    unsigned dataLen;
    struct {u8 cmd;} hdr;
    addrInfo_t addrInfo;
    status_t (*clusterAppCb)(addrInfo_t*,u8,void*);
} zclIncoming_t;
static u8 wire[256], wire_len;
static unsigned callbacks;
static status_t zcl_sendCmd(u8 ep, epInfo_t *dst, u16 cluster, u8 cmd, u8 specific,
    u8 dir, u8 disable, u16 manu, u8 seq, u8 n, u8 *p) {
    (void)dst;
    assert(ep==1 && cluster==0x19 && specific && !dir && !disable && !manu && seq==0x81);
    wire[0]=cmd; memcpy(wire+1,p,n); wire_len=n+1; return 0x55;
}
"""

HARNESS = r"""
#define ADD(v) do {memcpy(wire+wire_len,&(v),sizeof(v)); wire_len+=sizeof(v);} while(0)
static status_t receive(addrInfo_t *a,u8 cmd,void *arg) {
    (void)a; callbacks++; wire_len=0;
    switch(cmd) {
        case 0: {
            ota_imageNotify_t *p=arg;
            ADD(p->payloadType); ADD(p->queryJitter);
            if(p->payloadType>=1) ADD(p->manuCode);
            if(p->payloadType>=2) ADD(p->imageType);
            if(p->payloadType==3) ADD(p->newFileVer);
            break;
        }
        case 2: {
            ota_queryNextImageRsp_t *p=arg;
            ADD(p->st); if(!p->st){ADD(p->manuCode); ADD(p->imageType); ADD(p->fileVer); ADD(p->imageSize);}
            break;
        }
        case 5: {
            ota_imageBlockRsp_t *p=arg;
            ADD(p->st);
            if(!p->st) {
                ADD(p->rsp.success.manuCode); ADD(p->rsp.success.imageType);
                ADD(p->rsp.success.fileVer); ADD(p->rsp.success.fileOffset); ADD(p->rsp.success.dataSize);
                memcpy(wire+wire_len,p->rsp.success.data,p->rsp.success.dataSize);
                wire_len+=p->rsp.success.dataSize;
            } else if(p->st==0x97) {
                ADD(p->rsp.wait.currTime); ADD(p->rsp.wait.reqTime); ADD(p->rsp.wait.blockReqDelay);
            }
            break;
        }
        case 7: {
            ota_upgradeEndRsp_t *p=arg;
            ADD(p->manuCode); ADD(p->imageType); ADD(p->fileVer); ADD(p->currentTime); ADD(p->upgradeTime);
            break;
        }
        case 9: {
            ota_querySpecFileRsp_t *p=arg;
            ADD(p->st); if(!p->st){ADD(p->manuCode); ADD(p->imageType); ADD(p->fileVer); ADD(p->imageSize);}
            break;
        }
        default: assert(0);
    }
    return 0x55;
}
typedef status_t (*decoder)(zclIncoming_t*);
static void verify(decoder old,decoder revised,u8 cmd,u8 *payload,unsigned len) {
    zclIncoming_t in={.pData=payload,.dataLen=len,.hdr={cmd},.clusterAppCb=receive};
    assert(old(&in)==0x55);
    assert(wire_len==len && !memcmp(wire,payload,len));
    assert(revised(&in)==0x55);
    assert(wire_len==len && !memcmp(wire,payload,len));
    for(unsigned n=0;n<len;n++) {
        unsigned before=callbacks; in.dataLen=n;
        assert(revised(&in)==0x80 && callbacks==before);
    }
    in.dataLen=len; in.clusterAppCb=0;
    assert(revised(&in)==1 && old(&in)==1);
}
#define TX_COMPARE(name,req) do { \
    assert(legacy_##name(1,&ep,0,0x81,&req)==0x55); \
    u8 saved[256],size=wire_len; memcpy(saved,wire,size); \
    assert(name(1,&ep,0,0x81,&req)==0x55); \
    assert(wire_len==size && !memcmp(wire,saved,size)); \
} while(0)
int main(void) {
    epInfo_t ep={0};
    for (unsigned k=0;k<256;k++) {
        u32 v=0x76543210u ^ (k*0x01010101u);
        for(unsigned fc=0;fc<4;fc++) {
            ota_queryNextImageReq_t q={.fc=fc&1,.manuCode=0x1141,.imageType=0x0232,.curFileVer=v,.hdrwareVer=k*257};
            TX_COMPARE(zcl_ota_queryNextImageReqSend,q);
            ota_imageBlockReq_t b={.fc=fc,.manuCode=0x1141,.imageType=0x0232,.fileVer=v,.fileOffset=~v,.maxDataSize=k,.blockReqDelay=k*257};
            for(unsigned i=0;i<8;i++) b.reqNodeAddr[i]=k+i;
            TX_COMPARE(zcl_ota_imageBlockReqSend,b);
        }
        ota_upgradeEndReq_t e={.st=k,.manuCode=0x1141,.imageType=0x0232,.fileVer=v};
        TX_COMPARE(zcl_ota_upgradeEndReqSend,e);
    }
    u8 p[64];
    for(unsigned k=0;k<100;k++) {
        for(unsigned i=0;i<sizeof(p);i++) p[i]=k*37+i*13;
        for(unsigned kind=0;kind<4;kind++) {
            p[0]=kind;
            verify(legacy_zcl_ota_imageNotifyPrc,zcl_ota_imageNotifyPrc,0,p,kind==3?10:2+kind*2);
        }
        p[0]=0;
        verify(legacy_zcl_ota_queryNextImageRspPrc,zcl_ota_queryNextImageRspPrc,2,p,13);
        verify(legacy_zcl_ota_queryDeviceSpecificFileRspPrc,zcl_ota_queryDeviceSpecificFileRspPrc,9,p,13);
        p[13]=k%49;
        verify(legacy_zcl_ota_imageBlockRspPrc,zcl_ota_imageBlockRspPrc,5,p,14+p[13]);
        p[0]=0x97;
        verify(legacy_zcl_ota_imageBlockRspPrc,zcl_ota_imageBlockRspPrc,5,p,11);
        p[0]=0x95;
        verify(legacy_zcl_ota_imageBlockRspPrc,zcl_ota_imageBlockRspPrc,5,p,1);
        verify(legacy_zcl_ota_queryNextImageRspPrc,zcl_ota_queryNextImageRspPrc,2,p,1);
        verify(legacy_zcl_ota_queryDeviceSpecificFileRspPrc,zcl_ota_queryDeviceSpecificFileRspPrc,9,p,1);
        verify(legacy_zcl_ota_upgradeEndRspPrc,zcl_ota_upgradeEndRspPrc,7,p,16);
    }
    return 0;
}
"""


def protocol(sdkroot):
    raw = (sdkroot / 'zigbee/zcl/ota_upgrading/zcl_ota.c').read_text()
    header = (sdkroot / 'zigbee/zcl/ota_upgrading/zcl_ota.h').read_text()
    types = header[header.rfind('typedef struct', 0, header.index('ota_imageNotify_t;')):
                   header.index('ota_imageBlockRsp_t;') + len('ota_imageBlockRsp_t;')]
    revised = compact.zcl_source(raw)
    c = STUB + types + compact.LAYOUT
    for name in [*compact.SEND, *RECEIVE]:
        c += '\n' + function(raw, name).replace(name, 'legacy_' + name, 1)
        c += '\n' + function(revised, name)
    with tempfile.TemporaryDirectory() as tmp:
        path = pathlib.Path(tmp)
        (path / 'ota.c').write_text(c + HARNESS)
        subprocess.run(['cc', '-std=c99', '-O2', '-fsanitize=undefined', '-fno-sanitize-recover=all',
                        str(path / 'ota.c'), '-o', str(path / 'ota')], check=True)
        subprocess.run([str(path / 'ota')], check=True)
    print('v0161 OTA wire parity and truncated-input rejection passed', flush=True)


STREAM_FIXTURE = """
typedef struct { ota_hdrFields_t hdrInfo; } ota_updateInfo_t;
static ota_updateInfo_t update, *pOtaUpdateInfo = &update;
static struct { u8 clientOtaFlg; } otaClientInfo;
static u32 zcl_attr_fileOffset;
static u16 zcl_attr_downloadZigbeeStackVer;
#define ZCL_STA_INVALID_IMAGE 0x96
"""

STREAM_CHECKS = """
static void reset(void) {
    memset(&update, 0, sizeof(update));
    zcl_attr_fileOffset = zcl_attr_downloadZigbeeStackVer = 0;
    otaClientInfo.clientOtaFlg = OTA_FLAG_IMAGE_MAGIC_0;
    pOtaUpdateInfo = &update;
}

int main(void) {
    u8 wire[] = {0x1e, 0xf1, 0xee, 0x0b, 0, 1, 56, 0, 0, 0,
                 0x41, 0x11, 0x32, 2, 1, 0x30, 0x62, 1, 2, 0};
    reset();
    assert(!legacy(wire, sizeof(wire)));
    ota_hdrFields_t expected = update.hdrInfo;
    for (unsigned split = 1; split < sizeof(wire); ++split) {
        reset();
        assert(!compact(wire, split));
        assert(!compact(wire + split, sizeof(wire) - split));
        assert(otaClientInfo.clientOtaFlg == OTA_FLAG_IMAGE_CONT_HDR);
        assert(zcl_attr_downloadZigbeeStackVer == ZB_STACKVER_PRO);
        assert(!memcmp(&expected, &update.hdrInfo, sizeof(expected)));
    }

    reset();
    pOtaUpdateInfo = 0;
    assert(compact(wire, sizeof(wire)) == ZCL_STA_INVALID_IMAGE);
    reset();
    wire[2] ^= 1;
    assert(compact(wire, sizeof(wire)) == ZCL_STA_INVALID_IMAGE);
    assert(zcl_attr_fileOffset == 2);
    reset();
    wire[2] ^= 1;
    wire[19] = 1;
    assert(compact(wire, sizeof(wire)) == ZCL_STA_INVALID_IMAGE);
    assert(zcl_attr_fileOffset == 19);
    return 0;
}
"""


def stream_header(sdkroot):
    header = (sdkroot / 'zigbee/ota/ota.h').read_text()
    raw = (sdkroot / 'zigbee/ota/ota.c').read_text()
    raw = raw.replace('\r', '')
    revised = compact.stream_header_source(raw)
    typedefs = header[header.rfind('typedef enum', 0, header.index('ZB_STACKVER_2006')):
                      header.index('} otaFlg_t;') + len('} otaFlg_t;')]
    offsets = '\n'.join(line for line in header.splitlines()
                        if line.startswith(('#define OTA_HDR_LEN_OFFSET', '#define OTA_STACK_VER_OFFSET')))
    magic = raw[raw.index('const u8 otaHdrMagic[]'):raw.index('};', raw.index('const u8 otaHdrMagic[]')) + 2]
    c = STUB + '\n#define _attribute_packed_ __attribute__((packed))\n'
    c += '\n'.join((offsets, typedefs, magic, STREAM_FIXTURE, compact.STREAM_HEADER_LAYOUT))
    for name, source in [('legacy', raw), ('compact', revised)]:
        parser = compact.image_data_source(source)
        start = parser.index('        switch (otaClientInfo.clientOtaFlg) {'
                             if name == 'legacy' else '        unsigned byte = ')
        end = parser.index('        case OTA_FLAG_IMAGE_CONT_HDR:' if name == 'legacy' else ' else switch', start)
        block = parser[start:end] + ('        }' if name == 'legacy' else '')
        c += f'\nstatic u8 {name}(u8 *pData, u8 len) {{\n'
        c += '    for (u8 i = 0; i < len; ++i, ++zcl_attr_fileOffset) {\n' + block
        c += '\n    }\n    return ZCL_STA_SUCCESS;\n}\n'
    with tempfile.TemporaryDirectory() as tmp:
        path = pathlib.Path(tmp)
        (path / 'ota.c').write_text(c + STREAM_CHECKS)
        subprocess.run(['cc', '-std=c99', '-O2', '-fsanitize=undefined', '-fno-sanitize-recover=all',
                        str(path / 'ota.c'), '-o', str(path / 'ota')], check=True)
        subprocess.run([str(path / 'ota')], check=True)
    print('v0162 OTA header parity and split-header decoding passed', flush=True)


if __name__ == '__main__':
    sdkroot = pathlib.Path(sys.argv[1])
    protocol(sdkroot)
    stream_header(sdkroot)
