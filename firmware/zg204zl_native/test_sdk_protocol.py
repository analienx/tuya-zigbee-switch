"""Hosted protocol regressions for the pinned Telink ZCL source."""
import ctypes as C
import pathlib
import random
import re
import subprocess
import sys
import tempfile

import sdk_release_overlay as sdk
import parent_sdk_overlay

STUB = r"""
#include <stdint.h>
#include <stdbool.h>
#include <stdlib.h>
#include <string.h>
#define _CODE_ZCL_
typedef uint8_t u8;typedef uint16_t u16;typedef uint32_t u32,u24;
typedef int8_t s8;typedef int16_t s16;typedef int32_t s32,s24;
typedef u8 status_t;
#define TRUE 1
#define FALSE 0
#define RET_OK 0
#define LO_UINT16(v) ((u8)(v))
#define HI_UINT16(v) ((u8)((v)>>8))
#define TL_SETSTRUCTCONTENT(s,v) memset(&(s),v,sizeof(s))
#define APS_SHORT_DSTADDR_WITHEP 2
#define APS_TX_OPT_SECURITY_ENABLED 1
#define APS_TX_OPT_ACK_TX 4
#define SECURITY_IN_APSLAYER 2
#define ZCL_STA_SUCCESS 0
#define ZCL_STA_INSUFFICIENT_SPACE 0x89
#define ZCL_STA_MALFORMED_COMMAND 0x80
#define ZCL_STA_CMD_HAS_RESP 0xff
#define ZCL_CMD_DISCOVER_ATTR_RSP 0x0d
#define ZCL_CMD_DISCOVER_ATTR_EXTD_RSP 0x16
#define ZCL_CMD_DEFAULT_RSP 0x0b
#define ZCL_FRAME_TYPE_SPECIFIC_CMD 1
#define ZCL_FRAME_TYPE_PROFILE_CMD 0
#define ACCESS_CONTROL_EXT_MASK 7
typedef struct {union {u16 shortAddr;u8 ext[8];} dstAddr;u16 profileId,aliasSrcAddr;
    u8 useAlias,aliasSeqNum,dstAddrMode,dstEp,txOptions,radius;} epInfo_t;
typedef struct {u16 cluster_id,profile_id,src_short_addr;u8 dst_ep,src_ep,security_status,lqi;s8 rssi;} ind_t;
typedef struct {ind_t indInfo;} apsdeDataInd_t;
typedef union {u8 byte;struct {u8 type:2,manufSpec:1,dir:1,disDefResp:1,reserved:3;} bf;} zclFrmCtrl_t;
typedef struct {u16 manufCode;zclFrmCtrl_t frmCtrl;u8 seqNum,cmd;} hdr_t;
typedef struct {apsdeDataInd_t *msg;hdr_t hdr;u8 *pData;u16 dataLen;void *attrCmd;} zclIncoming_t;
typedef struct {u16 id;u8 type,access;u8 *data;} zclAttrInfo_t;
typedef struct {const zclAttrInfo_t *attrTable;u8 attrNum;} clusterInfo_t;
typedef struct {u16 startAttr;u8 maxAttrIDs;} zclDiscoverAttrCmd_t;
typedef struct {u16 attrID;u8 dataType;} zclDiscoverAttrInfo_t;
typedef struct {u16 attrID;u8 dataType,accessControl;} zclExtAttrInfo_t;
typedef struct {u8 discComplete,numAttr;zclDiscoverAttrInfo_t attrList[];} zclDiscoverAttrRspCmd_t;
typedef struct {u8 discComplete,numAttr;zclExtAttrInfo_t extAttrInfo[];} zclDiscoverAttrExtRspCmd_t;
static unsigned allocs, fail_at, present, outlen, sent, live;
static u8 wire[1100];
static u8 epdata[32];
static zclAttrInfo_t attrs[255];
static clusterInfo_t cluster;
static void *ev_buf_allocate(u16 n){allocs++;if(allocs==fail_at)return NULL;void *p=calloc(1,n);if(p)live++;return p;}
static void ev_buf_free(void *p){if(p){live--;free(p);}}
static clusterInfo_t *zcl_findCluster(u8 e,u16 c){(void)e;(void)c;return present?&cluster:NULL;}
static status_t af_dataSend(u8 srcEp,epInfo_t *dest,u16 cid,u16 n,u8 *p,u8 *aps){
    sent++;outlen=n;memcpy(wire,p,n);
    epdata[0]=srcEp;epdata[1]=dest->dstEp;epdata[2]=dest->txOptions;epdata[3]=dest->dstAddrMode;
    epdata[4]=LO_UINT16(dest->dstAddr.shortAddr);epdata[5]=HI_UINT16(dest->dstAddr.shortAddr);
    epdata[6]=LO_UINT16(dest->profileId);epdata[7]=HI_UINT16(dest->profileId);
    epdata[8]=LO_UINT16(cid);epdata[9]=HI_UINT16(cid);
    epdata[10]=dest->useAlias;epdata[11]=dest->aliasSeqNum;epdata[12]=dest->radius;
    epdata[13]=LO_UINT16(dest->aliasSrcAddr);epdata[14]=HI_UINT16(dest->aliasSrcAddr);
    *aps=0x5a;
    return RET_OK;
}
"""


def parent_write_protocol(sdkroot):
    original = (sdkroot / sdk.ZCL).read_text()
    release = sdk.sources(sdkroot)[sdk.ZCL]
    header = (sdkroot / parent_sdk_overlay.HEADER).read_text()
    parent = parent_sdk_overlay.sources(release, header)[sdk.ZCL]
    structs = '\n'.join(re.search(r'typedef struct \{[^}]*\} ' + name + r';', header).group()
                        for name in ('zclWriteRec_t', 'zclWriteCmd_t', 'zclWriteRspStatus_t', 'zclWriteRspCmd_t',
                                     'zclReadCmd_t', 'zclReadRspStatus_t', 'zclReadRspCmd_t'))
    legacy_report = '\n'.join(re.search(r'typedef struct \{[^}]*\} ' + name + r';', header).group()
                              for name in ('zclReport_t', 'zclReportCmd_t'))
    src = STUB + structs + legacy_report + r"""
#define BUILD_U16(a,b) ((u16)((a) | ((u16)(b) << 8)))
#define ZCL_CMD_WRITE 2
#define ZCL_CMD_WRITE_RSP 4
#define ZCL_CMD_WRITE_NO_RSP 5
#define ZCL_CMD_READ_RSP 1
#define ZCL_STA_FAILURE 1
#define ZCL_STA_UNSUPPORTED_ATTRIBUTE 0x86
#define ZCL_STA_WRITE_ONLY 0x8f
#define ZCL_STA_INVALID_FIELD 0x85
#define ACCESS_CONTROL_READ 1
typedef zclWriteCmd_t report_record_t;
static struct { u8 lastMessageLQI; s8 lastMessageRSSI; } g_sysDiags;
static u8 value[] = {2, 0x51, 0x86};
static zclAttrInfo_t readable[] = {{1, 0x20, 1, value}, {2, 0x21, 1, value},
                                  {3, 0x41, 1, value}, {4, 0x20, 0, value}, {5, 0x20, 1, NULL}};
static zclAttrInfo_t *zcl_findAttribute(u8 ep, u16 cluster, u16 id) {
    if (ep != 1 || cluster != 0xfc70) abort();
    return id >= 1 && id <= 5 ? &readable[id - 1] : NULL;
}
static u16 zcl_getAttrSize(u8 type, u8 *data) {
    return type == 0x41 ? (u16)(1 + data[0]) : type == 0x21 ? 2 : 1;
}
static unsigned applied, checked, denied;
static u8 zcl_attrWrite(u8 endpoint, u16 cluster, zclWriteRec_t *record, bool apply) {
    if (endpoint != 1 || cluster != 0xfc70) abort();
    if (!apply) ++checked;
    if ((denied & (1u << record->attrID))) return 0x88;
    if (apply) applied |= 1u << record->attrID;
    return 0;
}
"""
    for name in ('zcl_buildHdr', 'zcl_sendCmd', 'zcl_writeRsp', 'zcl_parseInWriteCmd',
                 'zcl_attrRead', 'zcl_parseInReadCmd', 'zcl_readRsp'):
        src += '\n' + sdk.function(original, name)
    for name in ('sdk_reply_target', 'sdk_write_attributes', 'zcl_writeHandler', 'zcl_writeUndividedHandler',
                 'sdk_read_payload', 'zcl_readHandler'):
        src += '\n' + sdk.function(parent, name)
    for name in ('zcl_writeHandler', 'zcl_writeUndividedHandler', 'zcl_parseInReportCmd', 'zcl_readHandler'):
        src += '\n' + sdk.function(original, name).replace(name, 'legacy_' + name, 1)
    revised_report = sdk.function(parent, 'zcl_parseInReportCmd')
    src += '\n' + revised_report.replace('zclReportCmd_t', 'report_record_t')
    src += r"""
int compare_report(void) {
    u8 request[] = {1,0,0x20,0xff, 2,0,0x21,0x76,0x54, 3,0,0x41,2,0x19,0x93};
    zclIncoming_t cmd = {.pData=request,.dataLen=sizeof request};
    zclReportCmd_t *a = legacy_zcl_parseInReportCmd(&cmd);
    report_record_t *b = zcl_parseInReportCmd(&cmd);
    if (!a || !b || a->numAttr != 3 || a->numAttr != b->numAttr) return 0;
    for (u8 i=0; i<a->numAttr; ++i) {
        zclReport_t *x=&a->attrList[i];
        zclWriteRec_t *y=&b->attrList[i];
        if (x->attrID != y->attrID || x->dataType != y->dataType ||
            memcmp(x->attrData,y->attrData,zcl_getAttrSize(x->dataType,x->attrData))) return 0;
    }
    ev_buf_free(a); ev_buf_free(b);
    return !live;
}
unsigned run_write(int candidate, int mode, int failures, int secure, int direction, int allocation, u8 *out) {
    allocs=sent=outlen=live=applied=checked=0;fail_at=allocation;denied=failures;
    u8 request[] = {1,0,0x20,0xff, 2,0,0x21,0x76,0x54, 3,0,0x41,2,0x19,0x93};
    apsdeDataInd_t msg={.indInfo={.cluster_id=0xfc70,.profile_id=0x104,.src_short_addr=0x1234,
                                 .dst_ep=1,.src_ep=2,.security_status=secure}};
    zclIncoming_t cmd={.msg=&msg,.hdr={.cmd=mode,.manufCode=0x1141,.seqNum=0x81},.pData=request,.dataLen=sizeof request};
    cmd.hdr.frmCtrl.bf.dir=direction;
    u8 status = mode == 3 ? (candidate ? zcl_writeUndividedHandler(&cmd) : legacy_zcl_writeUndividedHandler(&cmd)) :
                            (candidate ? zcl_writeHandler(&cmd) : legacy_zcl_writeHandler(&cmd));
    ev_buf_free(cmd.attrCmd);
    out[0]=status;out[1]=sent;out[2]=applied;out[3]=checked;out[4]=live;
    if (!sent) return 5;
    memcpy(out+5,epdata,17);memcpy(out+22,wire,outlen);
    return 22+outlen;
}
unsigned run_read(int candidate, int count, int secure, int direction, int allocation, u8 *out) {
    allocs=sent=outlen=live=0;fail_at=allocation;
    u8 request[] = {1,0,2,0,3,0,4,0,5,0,0xff,0xff,1,0};
    apsdeDataInd_t msg={.indInfo={.cluster_id=0xfc70,.profile_id=0x104,.src_short_addr=0x1234,
                                 .dst_ep=1,.src_ep=2,.security_status=secure,.lqi=75,.rssi=-68}};
    zclIncoming_t cmd={.msg=&msg,.hdr={.manufCode=0x1141,.seqNum=0x81},.pData=request,.dataLen=count*2};
    cmd.hdr.frmCtrl.bf.dir=direction;
    u8 status = candidate ? zcl_readHandler(&cmd) : legacy_zcl_readHandler(&cmd);
    out[0]=status;out[1]=sent;out[2]=g_sysDiags.lastMessageLQI;out[3]=(u8)g_sysDiags.lastMessageRSSI;
    ev_buf_free(cmd.attrCmd);
    out[4]=live;
    if (!sent) return 5;
    memcpy(out+5,epdata,17);memcpy(out+22,wire,outlen);
    return 22+outlen;
}
"""
    with tempfile.TemporaryDirectory() as tmp:
        root = pathlib.Path(tmp)
        (root / 'write.c').write_text(src)
        subprocess.run(['cc', '-shared', '-fPIC', '-O2', str(root / 'write.c'), '-o', str(root / 'write.so')],
                       check=True)
        lib = C.CDLL(str(root / 'write.so'))
        assert lib.compare_report() == 1
        lib.run_write.argtypes = [C.c_int] * 6 + [C.c_void_p]
        for mode in (2, 3, 5):
            for failures in range(0, 16, 2):
                for secure in (0, 2):
                    for direction in (0, 1):
                        for allocation in range(4):
                            outputs = []
                            for candidate in (0, 1):
                                buffer = C.create_string_buffer(64)
                                size = lib.run_write(candidate, mode, failures, secure, direction, allocation, buffer)
                                outputs.append(buffer.raw[:size])
                            assert outputs[0] == outputs[1], (mode, failures, secure, direction, allocation)
        print('v0159 write and report parity passed', flush=True)
        lib.run_read.argtypes = [C.c_int] * 5 + [C.c_void_p]
        for count in range(8):
            for secure in (0, 1, 2):
                for direction in (0, 1):
                    for allocation in range(5):
                        args = (count, secure, direction, allocation)
                        outputs = []
                        for candidate in (0, 1):
                            buffer = C.create_string_buffer(100)
                            length = lib.run_read(candidate, *args, buffer)
                            outputs.append(buffer.raw[:length])
                        # The new path owns three allocations; the old path used four.
                        if allocation != 4:
                            assert outputs[0] == outputs[1], (args, outputs)
                        else:
                            assert outputs[1][1] == int(bool(secure)), (args, outputs)
                        assert not outputs[0][4] and not outputs[1][4]
        print('v0159 read parity passed through the APS handoff', flush=True)

def protocol(sdkroot):
    raw=(sdkroot/sdk.ZCL).read_text()
    report=(sdkroot/sdk.REPORT).read_text()
    candidate=sdk.sources(sdkroot)
    const=(sdkroot/'zigbee/zcl/zcl_const.h').read_text()
    utility=(sdkroot/'proj/common/utility.h').read_text()
    macros='\n'.join(l for l in const.splitlines() if re.match(r'#define\s+ZCL_DATA_TYPE_(?:U?INT)(?:8|16|24|32)\s',l))
    macros+='\n'+'\n'.join(l for l in utility.splitlines() if re.match(r'#define\s+BUILD_[US](?:16|24|32)\b',l))
    funcs=['zcl_buildHdr', 'zcl_sendCmd', 'zcl_parseInDiscAttrsCmd', 'zcl_discAttrsRsp',
           'zcl_discAttrsExtendedRsp', 'zcl_discAttrsHandler', 'zcl_discAttrsExtendedHandler']
    raw = raw.replace('\r', '')
    src=STUB+'\n'+macros+'\n'+'\n'.join(sdk.function(raw,n) for n in funcs)
    header = sdk.function(parent_sdk_overlay.compact_header(candidate[sdk.ZCL]), 'zcl_buildHdr')
    src += '\n' + header.replace('zcl_buildHdr', 'compact_header') + r"""
int header_matches(u8 specific, u8 direction, u8 disable, u16 manufacturer, u8 seq, u8 command) {
    u8 old[5] = {0xff, 0xee, 0xdd, 0xcc, 0xbb};
    u8 revised[5];
    memcpy(revised, old, sizeof(old));
    return zcl_buildHdr(old, specific, direction, disable, manufacturer, seq, command) ==
           compact_header(revised, specific, direction, disable, manufacturer, seq, command) &&
           !memcmp(old, revised, sizeof(old));
}
"""
    for n in ('sdk_reply_target','sdk_discover'):
        src+='\n'+sdk.function(candidate[sdk.ZCL],n)
    src += '\n' + sdk.function(parent_sdk_overlay.compact_discovery(candidate[sdk.ZCL]),
                               'sdk_discover').replace('sdk_discover', 'compact_discover')
    src += '\n' + sdk.function(raw, 'zcl_sendDfltRsp').replace('zcl_sendDfltRsp', 'legacy_default')
    src += '\n' + sdk.function(candidate[sdk.ZCL], 'zcl_sendDfltRsp')
    # Compile each real changed call site and its original counterpart. The
    # other handler logic stays in the SDK and contributes no address fields.
    address_tests = []
    for header in re.finditer(r'(?m)^_CODE_ZCL_ [^\n]*\b(zcl_\w+Handler)\(', raw):
        name = header[1]
        legacy = sdk.function(raw, name)
        if 'TL_SETSTRUCTCONTENT(dstEp, 0);' not in legacy:
            continue
        revised = sdk.function(candidate[sdk.ZCL], name)
        original_address = legacy[legacy.index('TL_SETSTRUCTCONTENT(dstEp, 0);'):]
        original_address = original_address[:original_address.index('\n\n', original_address.index('APS_TX_OPT_SECURITY_ENABLED;'))]
        revised_address = re.search(r'sdk_reply_target\(&dstEp, pCmd, [^\n]+;', revised)
        if not revised_address:
            continue  # Discovery is covered through its full handler below.
        address_tests.append(f'''    {{ /* {name} */
        epInfo_t dstEp, expected;
        memset(&dstEp, 0x33, sizeof(dstEp));
        {original_address}
        memcpy(&expected, &dstEp, sizeof(dstEp));
        memset(&dstEp, 0x55, sizeof(dstEp));
        {revised_address[0]}
        if (memcmp(&dstEp, &expected, sizeof(dstEp))) return 0;
    }}''')
    assert len(address_tests) == 5
    src += '\nint address_calls_match(zclIncoming_t *pCmd) {\n' + '\n'.join(address_tests) + '\n    return 1;\n}\n'
    src+='\n'+sdk.function(report,'reportableChangeValueChk').replace('reportableChangeValueChk','legacy_report')
    src+='\n'+sdk.function(candidate[sdk.REPORT],'sdk_report_load')+'\n'+sdk.function(candidate[sdk.REPORT],'reportableChangeValueChk')
    src+=r"""
int run_discovery(int optimized,int ext,int exists,int count,int start,int max,int secure,int dir,int failure,int len,u8 *out){
    present=exists;cluster.attrTable=attrs;cluster.attrNum=count;
    for(int i=0;i<count;i++){attrs[i].id=(i*17+3);attrs[i].type=(i+0x20)&255;attrs[i].access=i&15;}
    allocs=sent=outlen=live=0;fail_at=failure;memset(epdata,0,sizeof(epdata));
    apsdeDataInd_t msg={.indInfo={.cluster_id=0xfc70,.profile_id=0x104,.src_short_addr=0x1234,.dst_ep=1,.src_ep=2,.security_status=secure}};
    u8 req[3]={LO_UINT16(start),HI_UINT16(start),max};
    zclIncoming_t cmd={.msg=&msg,.hdr={.manufCode=0x1141,.seqNum=0x81},.pData=req,.dataLen=len};
    cmd.hdr.frmCtrl.bf.dir=dir;
    u8 status=optimized==2?compact_discover(&cmd,ext):optimized?sdk_discover(&cmd,ext):
        (ext?zcl_discAttrsExtendedHandler(&cmd):zcl_discAttrsHandler(&cmd));
    ev_buf_free(cmd.attrCmd);
    out[0]=status;out[1]=sent;out[2]=live;out[3]=LO_UINT16(outlen);out[4]=HI_UINT16(outlen);
    memcpy(out+5,epdata,17);memcpy(out+22,wire,outlen);
    return 22+outlen;
}
int run_default(int optimized, int secure, int dir, int manufacturer, u8 *out) {
    allocs=sent=outlen=live=0;fail_at=0;memset(epdata,0,sizeof(epdata));
    apsdeDataInd_t msg={.indInfo={.cluster_id=0x1234,.profile_id=0x0109,.src_short_addr=0xcdef,
                                 .dst_ep=11,.src_ep=53,.security_status=secure}};
    zclIncoming_t cmd={.msg=&msg,.hdr={.manufCode=manufacturer,.seqNum=0x81}};
    cmd.hdr.frmCtrl.bf.dir=dir;
    if (!address_calls_match(&cmd)) return -1;
    u8 status=optimized?zcl_sendDfltRsp(&cmd,4,0x86):legacy_default(&cmd,4,0x86);
    if (status || sent != 1 || live) return -1;
    memcpy(out,epdata,17);memcpy(out+17,wire,outlen);
    return 17+outlen;
}
"""
    with tempfile.TemporaryDirectory() as tmp:
        p=pathlib.Path(tmp);(p/'probe.c').write_text(src)
        subprocess.run(['cc','-shared','-fPIC','-O2','-fwrapv','-funsigned-char',str(p/'probe.c'),'-o',str(p/'probe.so')],check=True)
        lib=C.CDLL(str(p/'probe.so'))
        lib.header_matches.argtypes = [C.c_uint8] * 3 + [C.c_uint16] + [C.c_uint8] * 2
        for specific in (0, 1, 2, 255):
            for direction in (0, 1, 2, 255):
                for disable in (0, 1, 2, 255):
                    for manufacturer in (0, 1, 0x1141, 0xffff):
                        assert lib.header_matches(specific, direction, disable, manufacturer, 0x81, 0x0b)
        lib.run_discovery.argtypes=[C.c_int]*10+[C.c_void_p]
        lib.run_default.argtypes = [C.c_int]*4 + [C.c_void_p]
        for security in (0, 1, 2, 3):
            for direction in (0, 1):
                for manufacturer in (0, 0x1141):
                    outputs = []
                    for optimized in (0, 1):
                        buffer = C.create_string_buffer(24)
                        length = lib.run_default(optimized, security, direction, manufacturer, buffer)
                        assert length == (24 if manufacturer else 22)
                        outputs.append(buffer.raw[:length])
                    assert outputs[0] == outputs[1]
                    assert outputs[1][:10] == bytes([11, 53, 4 | (security >> 1), 2,
                                                     0xef, 0xcd, 9, 1, 0x34, 0x12])
                    header = bytes([0x10 | ((not direction) << 3) | (4 if manufacturer else 0)])
                    if manufacturer:
                        header += manufacturer.to_bytes(2, 'little')
                    assert outputs[1][17:] == header + bytes([0x81, 0x0b, 4, 0x86])
        def discovery(optimized, ext, exists, count, start, maximum, secure, direction,
                      allocation_failure=0, request_length=3):
            buffer = C.create_string_buffer(1122)
            length = lib.run_discovery(optimized, ext, exists, count, start, maximum,
                                       secure, direction, allocation_failure, request_length, buffer)
            return buffer.raw[:length]
        for name in ('legacy_report','reportableChangeValueChk'):
            f=getattr(lib,name);f.argtypes=[C.c_uint8,C.c_void_p,C.c_void_p,C.c_void_p];f.restype=C.c_bool
        count=0
        for ext in (0,1):
            for exists in (0,1):
                for size in (0,1,7,30,255):
                    for start in (0,3,4,50,65535):
                        for maximum in (0,1,5,255):
                            for secure in (0,2):
                                for direction in (0,1):
                                    args=(ext,exists,size,start,maximum,secure,direction)
                                    a = discovery(0, *args)
                                    b = discovery(1, *args)
                                    assert a==b,(args,a.hex(),b.hex())
                                    assert a == discovery(2, *args), args
                                    count+=1
        for extended in (0, 1):
            args = (1, extended, 1, 7, 0, 5, 2, 0)
            for position in (1, 2, 3):
                assert discovery(*args, allocation_failure=position)[:5] == bytes([0x89, 0, 0, 0, 0])
            for length in range(3):
                assert discovery(*args, request_length=length)[:5] == bytes([0x80, 0, 0, 0, 0])
            compact_args = (2, *args[1:])
            for position in (1, 2):
                assert discovery(*compact_args, allocation_failure=position)[:5] == bytes([0x89, 0, 0, 0, 0])
            for length in range(3):
                assert discovery(*compact_args, request_length=length)[:5] == bytes([0x80, 0, 0, 0, 0])
        print('Discovery exact payload/address/status equivalence vectors:', count, flush=True)
        rng=random.Random(157)
        mismatch={}
        total=0
        for base in (0x20,0x28):
            for width in range(1,5):
                code=base+width-1;maxval=(1<<(8*width))-1
                edge=[0,1,2,maxval,maxval-1,maxval//2,maxval//2+1]
                for p0,c0,r0 in [(p,c,r) for p in edge for c in edge for r in edge]+[tuple(rng.randrange(maxval+1) for _ in range(3)) for _ in range(10000)]:
                    a,b,d=[v.to_bytes(width,'little') for v in (p0,c0,r0)]
                    old=bool(lib.legacy_report(code,b,a,d));new=bool(lib.reportableChangeValueChk(code,b,a,d))
                    previous, current, threshold = (int.from_bytes(value, 'little', signed=base == 0x28)
                                                    for value in (a, b, d))
                    expected = previous != current and abs(previous - current) >= threshold
                    assert new == expected, (hex(code), previous, current, threshold, new)
                    if old!=new:
                        m=mismatch.setdefault(hex(code),[0,[p0,c0,r0,old,new]]);m[0]+=1
                    total+=1
        print('Reporting comparisons to mathematical reference:', total,
              'legacy differences:', mismatch, flush=True)
        assert set(mismatch) == {'0x2a', '0x2b'}, mismatch
        neg=(0xffffff).to_bytes(3,'little')
        zero=bytes(3);threshold=(2).to_bytes(3,'little')
        assert lib.legacy_report(0x2a, zero, neg, threshold)
        assert not lib.reportableChangeValueChk(0x2a, zero, neg, threshold)
if __name__=='__main__':
    sdkroot = pathlib.Path(sys.argv[1])
    protocol(sdkroot)
    parent_write_protocol(sdkroot)
