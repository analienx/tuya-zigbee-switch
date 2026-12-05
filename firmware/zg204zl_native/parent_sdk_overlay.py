"""Share equivalent ZCL write/report code in the v0159 SDK build."""
import hashlib

from native_release_overlay import once
from sdk_release_overlay import ZCL, function

HEADER = 'zigbee/zcl/zcl.h'
HEADER_SHA256 = '99b30f64b9fb2bbe25fdd2bc5a314602a08adeefd6b152243666ae1b9207d5fc'


def compact_header(source):
    # A single wire-byte store avoids five TC32 packed bitfield updates.
    old = function(source, 'zcl_buildHdr')
    new = once(old, '''    u8 *pBuf = buf;

    ((zclFrmCtrl_t *)pBuf)->bf.type = (clusterSpec) ? ZCL_FRAME_TYPE_SPECIFIC_CMD : ZCL_FRAME_TYPE_PROFILE_CMD;
    ((zclFrmCtrl_t *)pBuf)->bf.manufSpec = manufCode ? 1 : 0;
    ((zclFrmCtrl_t *)pBuf)->bf.dir = dir;
    ((zclFrmCtrl_t *)pBuf)->bf.disDefResp = disDefRsp;
    ((zclFrmCtrl_t *)pBuf)->bf.reserved = 0;

    pBuf++;''', '''    u8 *pBuf = buf;
    *pBuf++ = (clusterSpec ? ZCL_FRAME_TYPE_SPECIFIC_CMD : ZCL_FRAME_TYPE_PROFILE_CMD) |
              (manufCode ? 4 : 0) | ((dir & 1) << 3) | ((disDefRsp & 1) << 4);''')
    return once(source, old, new)


def compact_discovery(source):
    # The sensor's foundation hook has no Discover Attributes request handler.
    # Its response builder can read the validated three-byte request directly.
    old = function(source, 'sdk_discover')
    new = once(old, '''    zclDiscoverAttrCmd_t *cmd;
    epInfo_t dstEp;
    if (pCmd->dataLen < 3) return ZCL_STA_MALFORMED_COMMAND;
    cmd = zcl_parseInDiscAttrsCmd(pCmd);
    if (!cmd) return ZCL_STA_INSUFFICIENT_SPACE;
    pCmd->attrCmd = (void *)cmd;''', '''    epInfo_t dstEp;
    if (pCmd->dataLen < 3) return ZCL_STA_MALFORMED_COMMAND;
    u16 start = BUILD_U16(pCmd->pData[0], pCmd->pData[1]);
    u8 maximum = pCmd->pData[2];''')
    new = once(new, 'cmd->startAttr', 'start', expected=2)
    new = once(new, 'cmd->maxAttrIDs', 'maximum')
    return once(source, old, new)

WRITE_HANDLERS = """_CODE_ZCL_ static status_t sdk_write_attributes(zclIncoming_t *cmd, bool undivided)
{
    u16 cluster = cmd->msg->indInfo.cluster_id;
    u8 endpoint = cmd->msg->indInfo.dst_ep;
    zclWriteCmd_t *write = zcl_parseInWriteCmd(cmd);
    zclWriteRspCmd_t *response = NULL;
    u8 failed = 0;
    if (!write) return ZCL_STA_INSUFFICIENT_SPACE;
    cmd->attrCmd = write;
    if (undivided || cmd->hdr.cmd == ZCL_CMD_WRITE) {
        u8 capacity = write->numAttr ? write->numAttr : 1;
        response = ev_buf_allocate(sizeof(*response) + capacity * sizeof(response->attrList[0]));
        if (!response) return ZCL_STA_INSUFFICIENT_SPACE;
    }

    for (u8 i = 0; i < write->numAttr; ++i) {
        zclWriteRec_t *record = &write->attrList[i];
        u8 status = zcl_attrWrite(endpoint, cluster, record, !undivided);
        if (response && (undivided || status != ZCL_STA_SUCCESS)) {
            u8 slot = undivided ? i : failed;
            response->attrList[slot].status = status;
            response->attrList[slot].attrID = record->attrID;
            failed += status != ZCL_STA_SUCCESS;
        }
    }
    if (!response) return ZCL_STA_CMD_HAS_RESP;

    if (failed) response->numAttr = undivided ? write->numAttr : failed;
    else {
        if (undivided)
            for (u8 i = 0; i < write->numAttr; ++i)
                zcl_attrWrite(endpoint, cluster, &write->attrList[i], TRUE);
        response->numAttr = 1;
        response->attrList[0].status = ZCL_STA_SUCCESS;
    }

    epInfo_t dst;
    sdk_reply_target(&dst, cmd, undivided ? 0 : APS_TX_OPT_ACK_TX);
    u8 status = zcl_writeRsp(endpoint, &dst, cluster, cmd->hdr.manufCode, TRUE,
                             !cmd->hdr.frmCtrl.bf.dir, cmd->hdr.seqNum, response);
    ev_buf_free(response);
    return status == ZCL_STA_SUCCESS ? ZCL_STA_CMD_HAS_RESP : status;
}
"""


READ_HANDLER = """_CODE_ZCL_ static u16 sdk_read_payload(zclIncoming_t *cmd, zclReadCmd_t *read, u8 *out, u16 capacity)
{
    u16 length = 0;
    for (u8 i = 0; i < read->numAttr; ++i) {
        u8 status;
        u16 id = read->attrID[i];
        zclAttrInfo_t *attr = zcl_attrRead(cmd->msg->indInfo.dst_ep, cmd->msg->indInfo.cluster_id, id, &status);
        u16 size = attr ? zcl_getAttrSize(attr->type, attr->data) : 0;
        u32 record = attr ? 4u + size : 3u;
        if (record > capacity - length) return 0xffff;
        if (out) {
            out[0] = LO_UINT16(id);
            out[1] = HI_UINT16(id);
            out[2] = status;
            if (attr) {
                out[3] = attr->type;
                memcpy(out + 4, attr->data, size);
            }
            out += record;
        }
        length += record;
    }
    return length;
}

_CODE_ZCL_ status_t zcl_readHandler(zclIncoming_t *pCmd)
{
    g_sysDiags.lastMessageLQI = pCmd->msg->indInfo.lqi;
    g_sysDiags.lastMessageRSSI = pCmd->msg->indInfo.rssi;
    zclReadCmd_t *read = zcl_parseInReadCmd(pCmd);
    if (!read) return ZCL_STA_INSUFFICIENT_SPACE;
    pCmd->attrCmd = read;
    if (!pCmd->msg->indInfo.security_status) return ZCL_STA_FAILURE;
    u16 length = sdk_read_payload(pCmd, read, NULL, 0xfffe);
    if (length == 0xffff) return ZCL_STA_INSUFFICIENT_SPACE;
    u8 *out = ev_buf_allocate(length);
    if (!out) return ZCL_STA_INSUFFICIENT_SPACE;
    u8 status = ZCL_STA_INSUFFICIENT_SPACE;
    length = sdk_read_payload(pCmd, read, out, length);
    if (length != 0xffff) {
        epInfo_t dst;
        sdk_reply_target(&dst, pCmd, APS_TX_OPT_ACK_TX);
        status = zcl_sendCmd(pCmd->msg->indInfo.dst_ep, &dst, pCmd->msg->indInfo.cluster_id,
                             ZCL_CMD_READ_RSP, FALSE, !pCmd->hdr.frmCtrl.bf.dir, TRUE,
                             pCmd->hdr.manufCode, pCmd->hdr.seqNum, length, out);
    }
    ev_buf_free(out);
    return status == ZCL_STA_SUCCESS ? ZCL_STA_CMD_HAS_RESP : status;
}
"""


def sources(zcl, header):
    zcl = compact_discovery(compact_header(zcl))
    header = once(header, '''typedef struct {
    u16 attrID;                 //!< attribute ID
    u8 dataType;                //!< attribute data type
    u8 *attrData;               //!< this structure is allocated, so the data is HERE
} zclReport_t;''', 'typedef zclWriteRec_t zclReport_t;')
    header = once(header, '''typedef struct {
    u8 numAttr;                 //!< number of reports in the list
    zclReport_t attrList[];     //!< attribute report list
} zclReportCmd_t;''', 'typedef zclWriteCmd_t zclReportCmd_t;')
    report = function(zcl, 'zcl_parseInReportCmd')
    zcl = once(zcl, report, report.split('\n{')[0] + '\n{\n    return zcl_parseInWriteCmd(pCmd);\n}')
    for name, argument in (('zcl_writeHandler', 'FALSE'), ('zcl_writeUndividedHandler', 'TRUE')):
        old = function(zcl, name)
        body = old.split('\n{')[0] + f'\n{{\n    return sdk_write_attributes(pCmd, {argument});\n}}'
        zcl = once(zcl, old, (WRITE_HANDLERS + '\n' if argument == 'FALSE' else '') + body)
    zcl = once(zcl, function(zcl, 'zcl_readHandler'), READ_HANDLER.rstrip())
    return {ZCL: zcl, HEADER: header}


def updates(sdk, base_hashes):
    zcl = (sdk / ZCL).read_bytes()
    header = (sdk / HEADER).read_bytes()
    for name, body, pin in ((ZCL, zcl, base_hashes['SDK_z/' + ZCL]), (HEADER, header, HEADER_SHA256)):
        if hashlib.sha256(body).hexdigest() != pin:
            raise ValueError(f'{name} has a different SDK source hash')
    return {'SDK_z/' + name: body.encode() for name, body in
            sources(zcl.decode().replace('\r', ''), header.decode().replace('\r', '')).items()}
