"""Review-only probes against unchanged 6572412e optimization code."""
import ctypes as C
import importlib.util
import pathlib
import random
import re
import shutil
import struct
import subprocess
import sys
import tempfile

ROOT=pathlib.Path(__file__).resolve().parent
sys.path.insert(0,str(ROOT))
import adaptive_overlay
import footprint_experiment
import sdk_footprint_experiment as sdk

def native():
    with tempfile.TemporaryDirectory() as tmp:
        base=pathlib.Path(tmp)/'native-review'
        shutil.copytree(ROOT,base)
        for p,s in adaptive_overlay.native_sources(base/'native').items(): p.write_text(s)
        footprint_experiment.apply(base/'native','six-combined-round2')
        spec=importlib.util.spec_from_file_location('review_native',base/'test_native.py')
        mod=importlib.util.module_from_spec(spec);spec.loader.exec_module(mod)
        cls=mod.Native
        cls.setUpClass()
        try:
            t=cls();t.setUp()
            assert t.config()==0
            for i in range(7): t.fw.host_bind(i,100+i,1,2,0)
            t.event('nc_motion')
            assert t.fw.host_count()==0
            assert t.diag()[7]&16
            t.event('nc_absence')
            for i in range(6):
                assert t.frame(i)[2:4]==bytes([4,0]),(i,t.frame(i))
                t.ack(i)
            print('REVIEW unsolicited OFF after zero ON transmissions:',t.fw.host_count(),flush=True)
            assert t.fw.host_count()==6
            t.setUp();assert t.config()==0
            for i in range(7): t.fw.host_bind(i,100+i,0,2,1)
            t.event('nc_motion'); assert t.fw.host_count()==0
            t.advance(60001);t.fw.host_bind(6,0,0,0,0);t.fw.nc_service()
            assert not t.diag()[7]&16
            t.event('nc_motion')
            print('REVIEW group ON after overflow removed at 60s and fresh motion:',t.fw.host_count(),flush=True)
            assert t.fw.host_count()==0
        finally: cls.doClassCleanups()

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
#define ACCESS_CONTROL_EXT_MASK 7
typedef struct {union {u16 shortAddr;u8 ext[8];} dstAddr;u16 profileId,aliasSrcAddr;
    u8 useAlias,aliasSeqNum,dstAddrMode,dstEp,txOptions,radius;} epInfo_t;
typedef struct {u16 cluster_id,profile_id,src_short_addr;u8 dst_ep,src_ep,security_status;} ind_t;
typedef struct {ind_t indInfo;} apsdeDataInd_t;
typedef struct {u16 manufCode;union {u8 byte;struct {u8 dir:1;} bf;} frmCtrl;u8 seqNum;} hdr_t;
typedef struct {apsdeDataInd_t *msg;hdr_t hdr;u8 *pData;u16 dataLen;void *attrCmd;} zclIncoming_t;
typedef struct {u16 id;u8 type,access;} zclAttrInfo_t;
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
static status_t zcl_sendCmd(u8 srcEp,epInfo_t *dest,u16 cid,u8 cmd,u8 specific,u8 dir,u8 dis,u16 manu,u8 seq,u16 n,u8 *p){
    sent++;outlen=n;memcpy(wire,p,n);
    epdata[0]=srcEp;epdata[1]=dest->dstEp;epdata[2]=dest->txOptions;epdata[3]=dest->dstAddrMode;
    epdata[4]=LO_UINT16(dest->dstAddr.shortAddr);epdata[5]=HI_UINT16(dest->dstAddr.shortAddr);
    epdata[6]=LO_UINT16(dest->profileId);epdata[7]=HI_UINT16(dest->profileId);
    epdata[8]=LO_UINT16(cid);epdata[9]=HI_UINT16(cid);epdata[10]=cmd;epdata[11]=specific;
    epdata[12]=dir;epdata[13]=dis;epdata[14]=LO_UINT16(manu);epdata[15]=HI_UINT16(manu);epdata[16]=seq;
    return ZCL_STA_SUCCESS;
}
"""
def protocol(sdkroot):
    raw=(sdkroot/sdk.ZCL).read_text()
    report=(sdkroot/sdk.REPORT).read_text()
    candidate=sdk.sources(sdkroot,'sdk-combined')
    const=(sdkroot/'zigbee/zcl/zcl_const.h').read_text()
    utility=(sdkroot/'proj/common/utility.h').read_text()
    macros='\n'.join(l for l in const.splitlines() if re.match(r'#define\s+ZCL_DATA_TYPE_(?:U?INT)(?:8|16|24|32)\s',l))
    macros+='\n'+'\n'.join(l for l in utility.splitlines() if re.match(r'#define\s+BUILD_[US](?:16|24|32)\b',l))
    funcs=['zcl_parseInDiscAttrsCmd','zcl_discAttrsRsp','zcl_discAttrsExtendedRsp','zcl_discAttrsHandler','zcl_discAttrsExtendedHandler']
    src=STUB+'\n'+macros+'\n'+'\n'.join(sdk.function(raw,n) for n in funcs)
    for n in ('sdk_reply_target','sdk_discover'):
        src+='\n'+sdk.function(candidate[sdk.ZCL],n)
    src+='\n'+sdk.function(report,'reportableChangeValueChk').replace('reportableChangeValueChk','legacy_report')
    src+='\n'+sdk.function(candidate[sdk.REPORT],'sdk_report_load')+'\n'+sdk.function(candidate[sdk.REPORT],'reportableChangeValueChk')
    src+=r"""
int run_discovery(int optimized,int ext,int exists,int count,int start,int max,int secure,int dir,int failure,u8 *out){
    present=exists;cluster.attrTable=attrs;cluster.attrNum=count;
    for(int i=0;i<count;i++){attrs[i].id=(i*17+3);attrs[i].type=(i+0x20)&255;attrs[i].access=i&15;}
    allocs=sent=outlen=live=0;fail_at=failure;memset(epdata,0,sizeof(epdata));
    apsdeDataInd_t msg={.indInfo={.cluster_id=0xfc70,.profile_id=0x104,.src_short_addr=0x1234,.dst_ep=1,.src_ep=2,.security_status=secure}};
    u8 req[3]={LO_UINT16(start),HI_UINT16(start),max};
    zclIncoming_t cmd={.msg=&msg,.hdr={.manufCode=0x1141,.seqNum=0x81},.pData=req,.dataLen=3};
    cmd.hdr.frmCtrl.bf.dir=dir;
    u8 status=optimized?sdk_discover(&cmd,ext):(ext?zcl_discAttrsExtendedHandler(&cmd):zcl_discAttrsHandler(&cmd));
    ev_buf_free(cmd.attrCmd);
    out[0]=status;out[1]=sent;out[2]=live;out[3]=LO_UINT16(outlen);out[4]=HI_UINT16(outlen);
    memcpy(out+5,epdata,17);memcpy(out+22,wire,outlen);
    return 22+outlen;
}
"""
    with tempfile.TemporaryDirectory() as tmp:
        p=pathlib.Path(tmp);(p/'probe.c').write_text(src)
        subprocess.run(['cc','-shared','-fPIC','-O2','-fwrapv','-funsigned-char',str(p/'probe.c'),'-o',str(p/'probe.so')],check=True)
        lib=C.CDLL(str(p/'probe.so'))
        lib.run_discovery.argtypes=[C.c_int]*9+[C.c_void_p]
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
                                    args=(ext,exists,size,start,maximum,secure,direction,0)
                                    buf=C.create_string_buffer(1122);n=lib.run_discovery(0,*args,buf);a=buf.raw[:n]
                                    n=lib.run_discovery(1,*args,buf);b=buf.raw[:n]
                                    assert a==b,(args,a.hex(),b.hex())
                                    count+=1
        print('REVIEW discovery exact payload/address/status equivalence vectors:',count,flush=True)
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
                    if old!=new:
                        m=mismatch.setdefault(hex(code),[0,[p0,c0,r0,old,new]]);m[0]+=1
                    total+=1
        print('REVIEW reporting comparisons:',total,'legacy differences:',mismatch,flush=True)
        assert not (set(mismatch)-{'0x2b'}),mismatch
        neg=(0xffffff).to_bytes(3,'little')
        zero=bytes(3);threshold=(2).to_bytes(3,'little')
        print('REVIEW signed24 -1 to 0 at threshold 2: old',bool(lib.legacy_report(0x2a,zero,neg,threshold)),'new',bool(lib.reportableChangeValueChk(0x2a,zero,neg,threshold)),flush=True)
        assert lib.reportableChangeValueChk(0x2a,zero,neg,threshold)
        # Review-only evidence, not a promotion gate: legacy signed32 overflow is undefined C.
if __name__=='__main__':
    native()
    protocol(pathlib.Path(sys.argv[1]))
