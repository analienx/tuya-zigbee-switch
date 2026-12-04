"""Fail-closed SDK size overlays for hosted measurement and v0158 CI."""
import argparse
import hashlib
import json
import re
from pathlib import Path

ZCL = 'zigbee/zcl/zcl.c'
REPORT = 'zigbee/zcl/zcl_reporting.c'
PINS = {
    ZCL: '5f11eb33626af3821fc830b64bcbce79fb48633ea1ca00890b722144c17b2f2d',
    REPORT: 'ba31fbc5689ab6c8d5c1f2efcfc2e7b6bce739477033a9299d1110c1c229028a',
}
PROFILES = ('sdk-reference', 'sdk-reply', 'sdk-discovery', 'sdk-reporting',
            'sdk-combined', 'sdk-recovery')

def once(s, old, new):
    if s.count(old) != 1:
        raise ValueError(f'anchor count {s.count(old)}: {old[:100]}')
    return s.replace(old, new, 1)

def function(s, name):
    m = re.search(r'(?m)^_CODE_ZCL_ [^\n]*\b' + name + r'\([^;{}]*?\)\n\{', s)
    if not m:
        raise ValueError(name)
    return s[m.start():s.index('\n}',m.end())+2]

REPLY_HELPER = """_CODE_ZCL_ static __attribute__((noinline)) void sdk_reply_target(epInfo_t *dst, const zclIncoming_t *cmd, u8 ack)
{
    memset(dst, 0, sizeof(*dst));
    dst->dstEp = cmd->msg->indInfo.src_ep;
    dst->profileId = cmd->msg->indInfo.profile_id;
    dst->dstAddrMode = APS_SHORT_DSTADDR_WITHEP;
    dst->dstAddr.shortAddr = cmd->msg->indInfo.src_short_addr;
    dst->txOptions = ack;
    if (cmd->msg->indInfo.security_status & SECURITY_IN_APSLAYER)
        dst->txOptions |= APS_TX_OPT_SECURITY_ENABLED;
}
"""
def reply(s):
    anchor = function(s,'zcl_readHandler')
    s = once(s,anchor,REPLY_HELPER+'\n'+anchor)
    pat = r'(?m)^([ \t]+)TL_SETSTRUCTCONTENT\(dstEp, 0\);\n\n\1dstEp.dstEp = pCmd->msg->indInfo.src_ep;\n\1dstEp.profileId = pCmd->msg->indInfo.profile_id;\n\1dstEp.dstAddrMode = APS_SHORT_DSTADDR_WITHEP;\n\1dstEp.dstAddr.shortAddr = pCmd->msg->indInfo.src_short_addr;\n(\1dstEp.txOptions \|= APS_TX_OPT_ACK_TX;\n)?\1if \(pCmd->msg->indInfo.security_status & SECURITY_IN_APSLAYER\) \{\n\1    dstEp.txOptions \|= APS_TX_OPT_SECURITY_ENABLED;\n\1\}'
    s,n = re.subn(pat,lambda m:m[1]+'sdk_reply_target(&dstEp, pCmd, '+('APS_TX_OPT_ACK_TX' if m[2] else '0')+');',s)
    if n != 7: raise ValueError(f'reply occurrences: {n}')
    old=function(s,'zcl_sendDfltRsp')
    begin=old.index('    TL_SETSTRUCTCONTENT(dstEp, 0);')
    end=old.index('\n\n    buf[0]',begin)
    new=old[:begin]+"""    u8 dir = inMsg->hdr.frmCtrl.bf.dir ? 0 : 1;
    sdk_reply_target(&dstEp, inMsg, APS_TX_OPT_ACK_TX);"""+old[end:]
    return once(s,old,new)

DISCOVERY = """_CODE_ZCL_ static __attribute__((noinline)) status_t sdk_discover(zclIncoming_t *pCmd, u8 extended)
{
    u16 clusterId = pCmd->msg->indInfo.cluster_id;
    u8 endpoint = pCmd->msg->indInfo.dst_ep;
    u8 numAttr = 0, j = 0, complete = TRUE;
    u8 status, *buf, *out;
    u8 stride = extended ? 4 : 3;
    clusterInfo_t *cluster;
    zclDiscoverAttrCmd_t *cmd;
    epInfo_t dstEp;
    if (pCmd->dataLen < 3) return ZCL_STA_MALFORMED_COMMAND;
    cmd = zcl_parseInDiscAttrsCmd(pCmd);
    if (!cmd) return ZCL_STA_INSUFFICIENT_SPACE;
    pCmd->attrCmd = (void *)cmd;
    cluster = zcl_findCluster(endpoint, clusterId);
    if (cluster) {
        for (u8 i = 0; i < cluster->attrNum && numAttr < cmd->maxAttrIDs; i++)
            if (cluster->attrTable[i].id >= cmd->startAttr) numAttr++;
    }
    buf = (u8 *)ev_buf_allocate(1 + numAttr * stride);
    if (!buf) return ZCL_STA_INSUFFICIENT_SPACE;
    out = buf + 1;
    if (numAttr) {
        for (u8 i = 0; i < cluster->attrNum; i++) {
            const zclAttrInfo_t *entry = &cluster->attrTable[i];
            if (entry->id < cmd->startAttr) continue;
            if (j >= numAttr) { complete = FALSE; break; }
            *out++ = LO_UINT16(entry->id);
            *out++ = HI_UINT16(entry->id);
            *out++ = entry->type;
            if (extended) *out++ = entry->access & ACCESS_CONTROL_EXT_MASK;
            j++;
        }
    }
    buf[0] = complete;
    TL_SETSTRUCTCONTENT(dstEp, 0);
    dstEp.dstEp = pCmd->msg->indInfo.src_ep;
    dstEp.profileId = pCmd->msg->indInfo.profile_id;
    dstEp.dstAddrMode = APS_SHORT_DSTADDR_WITHEP;
    dstEp.dstAddr.shortAddr = pCmd->msg->indInfo.src_short_addr;
    if (pCmd->msg->indInfo.security_status & SECURITY_IN_APSLAYER)
        dstEp.txOptions |= APS_TX_OPT_SECURITY_ENABLED;
    status = zcl_sendCmd(endpoint, &dstEp, clusterId,
        extended ? ZCL_CMD_DISCOVER_ATTR_EXTD_RSP : ZCL_CMD_DISCOVER_ATTR_RSP,
        FALSE, !pCmd->hdr.frmCtrl.bf.dir, TRUE, pCmd->hdr.manufCode,
        pCmd->hdr.seqNum, 1 + numAttr * stride, buf);
    ev_buf_free(buf);
    return status == ZCL_STA_SUCCESS ? ZCL_STA_CMD_HAS_RESP : status;
}
"""
def discovery(s, shared_reply):
    std=function(s,'zcl_discAttrsHandler')
    ext=function(s,'zcl_discAttrsExtendedHandler')
    code=DISCOVERY
    if shared_reply:
        begin=code.index('    TL_SETSTRUCTCONTENT(dstEp, 0);')
        end=code.index('    status = zcl_sendCmd',begin)
        code=code[:begin]+'    sdk_reply_target(&dstEp, pCmd, 0);\n'+code[end:]
    s=once(s,std,code+'\n'+std.split('\n{')[0]+'\n{\n    return sdk_discover(pCmd, 0);\n}')
    return once(s,ext,ext.split('\n{')[0]+'\n{\n    return sdk_discover(pCmd, 1);\n}')

REPORT_IMPL = """_CODE_ZCL_ static __attribute__((noinline)) u32 sdk_report_load(const u8 *p, u8 width)
{
    u32 value = 0;
    for (u8 i = width; i; ) value = (value << 8) | p[--i];
    return value;
}

_CODE_ZCL_ bool reportableChangeValueChk(u8 dataType, u8 *curValue, u8 *prevValue, u8 *reportableChange)
{
    u8 width, sign = 0;
    u32 p, c, r;
    if (dataType >= ZCL_DATA_TYPE_UINT8 && dataType <= ZCL_DATA_TYPE_UINT32)
        width = dataType - ZCL_DATA_TYPE_UINT8 + 1;
    else if (dataType >= ZCL_DATA_TYPE_INT8 && dataType <= ZCL_DATA_TYPE_INT32) {
        width = dataType - ZCL_DATA_TYPE_INT8 + 1;
        /* Pinned SDK BUILD_S24 is zero-extended, not sign-extended. Preserve
         * its ordering. 8/16/32-bit signed order uses sign-bit bias. */
        sign = width != 3;
    } else return FALSE;
    p = sdk_report_load(prevValue, width);
    c = sdk_report_load(curValue, width);
    r = sdk_report_load(reportableChange, width);
    if (p == c) return FALSE;
    if (sign) {
        u32 bias = (u32)1 << (width * 8 - 1);
        if (r & bias) return TRUE;
        p ^= bias;
        c ^= bias;
    }
    /* Unsigned subtraction of ordered values avoids signed INT32 overflow. */
    return (p > c ? p - c : c - p) >= r;
}
"""
def reporting(s, signed24=False):
    implementation = REPORT_IMPL
    if signed24:
        implementation = once(implementation, """        /* Pinned SDK BUILD_S24 is zero-extended, not sign-extended. Preserve
         * its ordering. 8/16/32-bit signed order uses sign-bit bias. */
        sign = width != 3;""", """        /* Bias the wire sign bit to order all two's-complement widths. */
        sign = 1;""")
    return once(s, function(s, 'reportableChangeValueChk'), implementation.rstrip())

def sources(root, profile):
    result={}
    for name,pin in PINS.items():
        raw=(root/name).read_bytes()
        if hashlib.sha256(raw).hexdigest()!=pin: raise ValueError(f'{name} source pin mismatch')
        result[name]=raw.decode().replace('\r','')
    shared = profile in ('sdk-reply', 'sdk-combined', 'sdk-recovery')
    if shared: result[ZCL]=reply(result[ZCL])
    if profile in ('sdk-discovery', 'sdk-combined', 'sdk-recovery'):
        result[ZCL] = discovery(result[ZCL], shared)
    if profile in ('sdk-reporting', 'sdk-combined', 'sdk-recovery'):
        result[REPORT] = reporting(result[REPORT], signed24=profile == 'sdk-recovery')
    return result

if __name__=='__main__':
    parser=argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--source',type=Path,required=True)
    parser.add_argument('--profile',choices=PROFILES,required=True)
    args=parser.parse_args()
    outputs=sources(args.source,args.profile)
    for name,body in outputs.items():
        (args.source/name).write_bytes(body.encode())
    print(json.dumps({name:hashlib.sha256(body.encode()).hexdigest() for name,body in outputs.items()},indent=2))
