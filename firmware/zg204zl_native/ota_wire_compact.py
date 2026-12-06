"""v0161-only compact OTA serialization; preserve the pinned OTA client state machine."""
from native_release_overlay import once
from sdk_release_overlay import function

ZCL_OTA = 'SDK_z/zigbee/zcl/ota_upgrading/zcl_ota.c'
OTA = 'SDK_z/zigbee/ota/ota.c'

# TC32 is little endian. Copy only fields proven contiguous, never padding,
# pointers or entire structs. The compiler (including the target compiler)
# must prove the layout before compiling any of these copies.
LAYOUT = """
#define OTA_OFFSET(t, f) __builtin_offsetof(t, f)
#define OTA_ADJACENT(t, a, b, n) \\
    typedef char ota_layout_##t##_##a[(OTA_OFFSET(t, b) - OTA_OFFSET(t, a) == n) ? 1 : -1]
OTA_ADJACENT(ota_queryNextImageReq_t, manuCode, imageType, 2);
OTA_ADJACENT(ota_imageBlockReq_t, manuCode, imageType, 2);
OTA_ADJACENT(ota_imageBlockReq_t, fileVer, fileOffset, 4);
OTA_ADJACENT(ota_imageBlockReq_t, fileOffset, maxDataSize, 4);
OTA_ADJACENT(ota_upgradeEndReq_t, manuCode, imageType, 2);
OTA_ADJACENT(ota_imageNotify_t, payloadType, queryJitter, 1);
OTA_ADJACENT(ota_imageNotify_t, manuCode, imageType, 2);
OTA_ADJACENT(ota_queryNextImageRsp_t, manuCode, imageType, 2);
OTA_ADJACENT(ota_queryNextImageRsp_t, fileVer, imageSize, 4);
OTA_ADJACENT(ota_querySpecFileRsp_t, manuCode, imageType, 2);
OTA_ADJACENT(ota_querySpecFileRsp_t, fileVer, imageSize, 4);
OTA_ADJACENT(ota_imageBlockRspSuccess_t, manuCode, imageType, 2);
OTA_ADJACENT(ota_imageBlockRspSuccess_t, imageType, fileVer, 2);
OTA_ADJACENT(ota_imageBlockRspSuccess_t, fileVer, fileOffset, 4);
OTA_ADJACENT(ota_imageBlockRspSuccess_t, fileOffset, dataSize, 4);
OTA_ADJACENT(ota_imageBlockRspWait_t, currTime, reqTime, 4);
OTA_ADJACENT(ota_imageBlockRspWait_t, reqTime, blockReqDelay, 4);
OTA_ADJACENT(ota_upgradeEndRsp_t, manuCode, imageType, 2);
OTA_ADJACENT(ota_upgradeEndRsp_t, imageType, fileVer, 2);
OTA_ADJACENT(ota_upgradeEndRsp_t, fileVer, currentTime, 4);
OTA_ADJACENT(ota_upgradeEndRsp_t, currentTime, upgradeTime, 4);
#undef OTA_ADJACENT
"""

SEND = {
    'zcl_ota_queryNextImageReqSend': (
        'ota_queryNextImageReq_t', 'fc', [('manuCode', 4), ('curFileVer', 4)]),
    'zcl_ota_imageBlockReqSend': (
        'ota_imageBlockReq_t', 'fc', [('manuCode', 4), ('fileVer', 9)]),
    'zcl_ota_upgradeEndReqSend': (
        'ota_upgradeEndReq_t', 'st', [('manuCode', 4), ('fileVer', 4)]),
}


def send_source(s, name, typ, prefix, fields):
    old = function(s, name)
    start = old.index(f'    *pBuf++ = pReq->{prefix};')
    end = old.index('\n    if (pReq->fc', start) if prefix == 'fc' else old.index('\n\n    return zcl_sendCmd', start)
    # Copy from enclosing object, with layout checked above.
    new = f'    *pBuf++ = pReq->{prefix};\n'
    for field, n in fields:
        new += f'    memcpy(pBuf, (const u8 *)pReq + OTA_OFFSET({typ}, {field}), {n});\n    pBuf += {n};\n'
    return once(s, old, old[:start] + new.rstrip() + old[end:])


def receive_source(s, name, typ, decode):
    old = function(s, name)
    # Reuse the callback and its exact status return, changing only decoding.
    head = old[:old.index('    status_t status')]
    return once(s, old, head + f"""    u8 *pData = pInMsg->pData;
    unsigned n = pInMsg->dataLen;
    {typ} rsp;
    if (!pInMsg->clusterAppCb) return ZCL_STA_FAILURE;
{decode}
    return pInMsg->clusterAppCb(&pInMsg->addrInfo, pInMsg->hdr.cmd, &rsp);
}}""")


def zcl_source(s):
    anchor = function(s, 'zcl_ota_queryNextImageReqSend')
    s = once(s, anchor, LAYOUT + '\n' + anchor)
    for name, args in SEND.items():
        s = send_source(s, name, *args)
    s = receive_source(s, 'zcl_ota_imageNotifyPrc', 'ota_imageNotify_t', """    if (n < 2 || pData[0] > 3) return ZCL_STA_MALFORMED_COMMAND;
    unsigned kind = pData[0];
    unsigned required = kind == 3 ? 10 : 2 + kind * 2;
    if (n < required) return ZCL_STA_MALFORMED_COMMAND;
    memcpy(&rsp, pData, 2);
    if (kind) memcpy((u8 *)&rsp + OTA_OFFSET(ota_imageNotify_t, manuCode), pData + 2, kind == 1 ? 2 : 4);
    if (kind == 3) memcpy(&rsp.newFileVer, pData + 6, 4);""")
    for name, typ in (
        ('zcl_ota_queryNextImageRspPrc', 'ota_queryNextImageRsp_t'),
        ('zcl_ota_queryDeviceSpecificFileRspPrc', 'ota_querySpecFileRsp_t'),
    ):
        s = receive_source(s, name, typ, f"""    if (!n) return ZCL_STA_MALFORMED_COMMAND;
    rsp.st = pData[0];
    if (rsp.st == ZCL_STA_SUCCESS) {{
        if (n < 13) return ZCL_STA_MALFORMED_COMMAND;
        memcpy((u8 *)&rsp + OTA_OFFSET({typ}, manuCode), pData + 1, 4);
        memcpy((u8 *)&rsp + OTA_OFFSET({typ}, fileVer), pData + 5, 8);
    }}""")
    s = receive_source(s, 'zcl_ota_imageBlockRspPrc', 'ota_imageBlockRsp_t', """    if (!n) return ZCL_STA_MALFORMED_COMMAND;
    rsp.st = pData[0];
    if (rsp.st == ZCL_STA_SUCCESS) {
        if (n < 14 || n - 14 < pData[13]) return ZCL_STA_MALFORMED_COMMAND;
        memcpy(&rsp.rsp.success, pData + 1, 13);
        rsp.rsp.success.data = pData + 14;
    } else if (rsp.st == ZCL_STA_WAIT_FOR_DATA) {
        if (n < 11) return ZCL_STA_MALFORMED_COMMAND;
        memcpy(&rsp.rsp.wait, pData + 1, 10);
    }""")
    return receive_source(s, 'zcl_ota_upgradeEndRspPrc', 'ota_upgradeEndRsp_t', """    if (n < 16) return ZCL_STA_MALFORMED_COMMAND;
    memcpy(&rsp, pData, 16);""")


DESTINATION = """    memset((u8 *)&dstEpInfo, 0, sizeof(dstEpInfo));
    dstEpInfo.dstAddrMode = APS_SHORT_DSTADDR_WITHEP;
    dstEpInfo.dstAddr.shortAddr = dstAddr;
    dstEpInfo.dstEp = dstEp;
    dstEpInfo.profileId = profileId;
    dstEpInfo.txOptions |= APS_TX_OPT_ACK_TX;
    dstEpInfo.txOptions |= g_otaCtx.otaServerEpInfo.txOptions;"""

DESTINATION_HELPER = """static __attribute__((noinline)) void ota_request_target(epInfo_t *dst, u8 ep, u16 addr, u16 profile)
{
    memset(dst, 0, sizeof(*dst));
    dst->dstAddrMode = APS_SHORT_DSTADDR_WITHEP;
    dst->dstAddr.shortAddr = addr;
    dst->dstEp = ep;
    dst->profileId = profile;
    dst->txOptions = APS_TX_OPT_ACK_TX | g_otaCtx.otaServerEpInfo.txOptions;
}

"""


def ota_source(s):
    # Three client request send paths construct exactly the same APS destination.
    s = once(s, 'void ota_queryNextImageReq(u8 dstEp, u16 dstAddr, u16 profileId)\n{',
             DESTINATION_HELPER + 'void ota_queryNextImageReq(u8 dstEp, u16 dstAddr, u16 profileId)\n{')
    s = once(s, DESTINATION, '    ota_request_target(&dstEpInfo, dstEp, dstAddr, profileId);', expected=2)
    old = DESTINATION.replace('= dstAddr;', '= g_otaCtx.otaServerEpInfo.dstAddr.shortAddr;').replace(
        '= dstEp;', '= g_otaCtx.otaServerEpInfo.dstEp;').replace('= profileId;', '= g_otaCtx.otaServerEpInfo.profileId;')
    return once(s, old, '''    ota_request_target(&dstEpInfo, g_otaCtx.otaServerEpInfo.dstEp,
                       g_otaCtx.otaServerEpInfo.dstAddr.shortAddr, g_otaCtx.otaServerEpInfo.profileId);''')


# The pinned client zeroes its header buffer at the start of a download.
# The first twenty parser states consume one field byte each. Keep those
# state values and the two offset checks, while writing the packed wire bytes
# directly. The remaining parser and its CRC, flash and NV calls stay as-is.
STREAM_HEADER_STATES = (
    'MAGIC_0', 'MAGIC_1', 'MAGIC_2', 'MAGIC_3', 'HDR_VER1', 'HDR_VER2',
    'HDR_LEN1', 'HDR_LEN2', 'HDR_FC1', 'HDR_FC2', 'MANU_CODE1', 'MANU_CODE2',
    'TYPE1', 'TYPE2', 'FILE_VER1', 'FILE_VER2', 'FILE_VER3', 'FILE_VER4',
    'STACK_VER1', 'STACK_VER2', 'CONT_HDR',
)
STREAM_HEADER_FIELDS = (
    ('otaUpgradeFileID', 0), ('otaHdrVer', 4), ('otaHdrLen', 6),
    ('otaHdrFC', 8), ('manufacturerCode', 10), ('imageType', 12),
    ('fileVer', 14), ('zbStackVer', 18), ('otaHdrString', 20),
)

STREAM_HEADER_LAYOUT = ''.join(
    f'typedef char ota_header_state_{state}[(OTA_FLAG_IMAGE_{state} '
    f'- OTA_FLAG_IMAGE_MAGIC_0 == {offset}) ? 1 : -1];\n'
    for offset, state in enumerate(STREAM_HEADER_STATES)
) + ''.join(
    f'typedef char ota_header_field_{field}[(__builtin_offsetof(ota_hdrFields_t, '
    f'{field}) == {offset}) ? 1 : -1];\n'
    for field, offset in STREAM_HEADER_FIELDS
)

STREAM_HEADER_PARSE = """        unsigned byte = (unsigned)otaClientInfo.clientOtaFlg - OTA_FLAG_IMAGE_MAGIC_0;
        if (byte < 20) {
            if (!pOtaUpdateInfo || (byte < sizeof(otaHdrMagic) && pData[i] != otaHdrMagic[byte]))
                return ZCL_STA_INVALID_IMAGE;
            if ((byte != OTA_HDR_LEN_OFFSET && byte != OTA_STACK_VER_OFFSET) ||
                zcl_attr_fileOffset == byte) {
                ((u8 *)&pOtaUpdateInfo->hdrInfo)[byte] = pData[i];
                if (byte == OTA_STACK_VER_OFFSET + 1) {
                    if (pOtaUpdateInfo->hdrInfo.zbStackVer != ZB_STACKVER_PRO)
                        return ZCL_STA_INVALID_IMAGE;
                    zcl_attr_downloadZigbeeStackVer = ZB_STACKVER_PRO;
                }
                ++otaClientInfo.clientOtaFlg;
            }
        }"""


def image_data_source(s):
    start = s.index('u8 ota_imageDataProcess(u8 len, u8 *pData)\n{')
    return s[start:s.index('\n}', start) + 2]


def stream_header_source(s):
    parser = image_data_source(s)
    start = parser.index('        switch (otaClientInfo.clientOtaFlg) {')
    end = parser.index('        case OTA_FLAG_IMAGE_CONT_HDR:', start)
    revised = (parser[:start] + STREAM_HEADER_PARSE +
               ' else switch (otaClientInfo.clientOtaFlg) {\n' + parser[end:])
    return once(s, parser, STREAM_HEADER_LAYOUT + '\n' + revised)
