#include "electrical_measurement_cluster.h"
#include "cluster_common.h"
#include "consts.h"
#include "device_config/nvm_items.h"
#include "hal/nvm.h"
#include "hal/timer.h"
#include "hal/printf_selector.h"
#include "relay_cluster.h"
#ifdef BSEED_INCIDENT_JOURNAL
#include "base_components/incident_journal.h"
#endif
#include <string.h>

#define MEAS_TYPE_AC_ACTIVE      (1 << 0)
#define MEAS_TYPE_AC_REACTIVE    (1 << 1)
#define MEAS_TYPE_AC_APPARENT    (1 << 2)
#define MEAS_TYPE_PHASE_A        (1 << 3)

static uint32_t isqrt_u32(uint32_t x) {
    uint32_t res = 0;
    uint32_t bit = 1u << 30;

    while (bit > x)
        bit >>= 2;
    while (bit != 0) {
        if (x >= res + bit) {
            x  -= res + bit;
            res = (res >> 1) + bit;
        } else {
            res >>= 1;
        }
        bit >>= 2;
    }
    return res;
}

void elec_meas_derive_power(uint16_t voltage_cv, uint16_t current_ma,
                            int16_t active_power_w,
                            uint16_t *out_apparent_va,
                            int16_t *out_reactive_var,
                            int8_t *out_power_factor) {
    uint32_t s_va =
        (uint32_t)voltage_cv * (uint32_t)current_ma / 100000u;

    if (s_va > 0xFFFFu)
        s_va = 0xFFFFu;

    int32_t p     = active_power_w;
    int32_t p_abs = p < 0 ? -p : p;
    int8_t  pf    = 0;
    if (s_va > 0) {
        int32_t pf32 = p * 100 / (int32_t)s_va;
        if (pf32 > 100)
            pf32 = 100;
        else if (pf32 < -100)
            pf32 = -100;
        pf = (int8_t)pf32;
    }

    uint32_t q_var = 0;
    uint32_t s2    = s_va * s_va;
    uint32_t p2    = (uint32_t)(p_abs * p_abs);
    if (s2 > p2)
        q_var = isqrt_u32(s2 - p2);
    if (q_var > 0x7FFFu)
        q_var = 0x7FFFu;

    if (out_apparent_va)
        *out_apparent_va = (uint16_t)s_va;
    if (out_reactive_var)
        *out_reactive_var = (int16_t)q_var;
    if (out_power_factor)
        *out_power_factor = pf;
}

#define ELEC_MEAS_CAL_NV_MAGIC    0x484C5743u

typedef struct {
    uint32_t magic;
    uint32_t voltage_multiplier;
    uint32_t current_multiplier;
    uint32_t power_multiplier;
} elec_meas_cal_nv_t;

static electrical_measurement_cluster_t *g_elec_cluster = NULL;

static void elec_meas_run_overload_protection(
    electrical_measurement_cluster_t *cluster,
    const energy_meter_data_t *data);

static void elec_meas_save_calibration(
    electrical_measurement_cluster_t *cluster) {
    energy_meter_calibration_t cal;

    energy_meter_get_calibration(cluster->meter, &cal);
    elec_meas_cal_nv_t nv = {
        .magic              = ELEC_MEAS_CAL_NV_MAGIC,
        .voltage_multiplier = cal.voltage_multiplier,
        .current_multiplier = cal.current_multiplier,
        .power_multiplier   = cal.power_multiplier,
    };
    hal_nvm_write(NV_ITEM_ENERGY_CALIBRATION, sizeof(nv), (uint8_t *)&nv);
}

static uint8_t append_u32_dec(char *str, uint8_t pos, uint32_t value) {
    char    digits[10];
    uint8_t n = 0;

    do {
        digits[n++] = (char)('0' + (value % 10u));
        value      /= 10u;
    } while (value != 0);
    while (n > 0)
        str[pos++] = digits[--n];
    return pos;
}

static void elec_meas_refresh_calibration_values(
    electrical_measurement_cluster_t *cluster) {
    energy_meter_calibration_t cal;
    uint8_t pos = 0;

    energy_meter_get_calibration(cluster->meter, &cal);
    cluster->calibration_values.str[pos++] = 'V';
    pos = append_u32_dec(cluster->calibration_values.str, pos,
                         cal.voltage_multiplier);
    cluster->calibration_values.str[pos++] = 'A';
    pos = append_u32_dec(cluster->calibration_values.str, pos,
                         cal.current_multiplier);
    cluster->calibration_values.str[pos++] = 'W';
    pos = append_u32_dec(cluster->calibration_values.str, pos,
                         cal.power_multiplier);
    cluster->calibration_values.len = pos;
}

static void elec_meas_apply_calibration_values(
    electrical_measurement_cluster_t *cluster) {
    const char *str      = cluster->calibration_values.str;
    uint8_t     len      = cluster->calibration_values.len;
    uint32_t    mults[3] = { 0, 0, 0 };

    if (len >= sizeof(cluster->calibration_values.str))
        len = sizeof(cluster->calibration_values.str) - 1;

    for (uint8_t i = 0; i < len; i++) {
        int8_t channel = -1;
        if (str[i] == 'V')
            channel = 0;
        else if (str[i] == 'A')
            channel = 1;
        else if (str[i] == 'W')
            channel = 2;
        if (channel < 0)
            continue;

        /* Saturate rather than wrap: an overlong number must not alias to an
         * arbitrary small multiplier that the meter would then accept. */
        uint32_t value = 0;
        for (i++; i < len && str[i] >= '0' && str[i] <= '9'; i++) {
            uint32_t digit = (uint32_t)(str[i] - '0');
            value = value > (UINT32_MAX - digit) / 10u ? UINT32_MAX :
                    value * 10u + digit;
        }
        i--;
        mults[channel] = value;
    }

    energy_meter_set_calibration(cluster->meter, mults[0], mults[1],
                                 mults[2]);
    elec_meas_save_calibration(cluster);
}

static void elec_meas_overload_clamp(overload_config_t *c) {
    uint16_t hp = c->hard_power_w ? c->hard_power_w : OVERLOAD_HARD_POWER_W;
    uint16_t hc = c->hard_current_ma ? c->hard_current_ma
                                      : OVERLOAD_HARD_CURRENT_MA;

    if (c->power_limit_w > hp)
        c->power_limit_w = hp;
    if (c->current_limit_ma > hc)
        c->current_limit_ma = hc;
    if (c->reconnect_delay_s < 5)
        c->reconnect_delay_s = 5;
}

static void elec_meas_overload_mirror_to_attrs(
    electrical_measurement_cluster_t *cluster) {
    cluster->overload_power_limit     = cluster->overload.cfg.power_limit_w;
    cluster->overload_current_limit   = cluster->overload.cfg.current_limit_ma;
    cluster->overload_trip_delay      = cluster->overload.cfg.trip_delay_s;
    cluster->overvoltage_warn         = cluster->overload.cfg.overvoltage_cv;
    cluster->undervoltage_warn        = cluster->overload.cfg.undervoltage_cv;
    cluster->overload_reconnect_delay =
        cluster->overload.cfg.reconnect_delay_s;
    cluster->overload_alarm = (uint8_t)cluster->overload.alarm;
}

static void elec_meas_overload_save(
    electrical_measurement_cluster_t *cluster) {
    hal_nvm_write(NV_ITEM_OVERLOAD_CONFIG, sizeof(cluster->overload.cfg),
                  (uint8_t *)&cluster->overload.cfg);
}

static void elec_meas_overload_load(
    electrical_measurement_cluster_t *cluster) {
    overload_config_t nv;
    uint16_t          hard_power   = cluster->overload.cfg.hard_power_w;
    uint16_t          hard_current = cluster->overload.cfg.hard_current_ma;

    if (hal_nvm_read(NV_ITEM_OVERLOAD_CONFIG, sizeof(nv), (uint8_t *)&nv) ==
        HAL_NVM_SUCCESS) {
        cluster->overload.cfg = nv;
    }
    cluster->overload.cfg.hard_power_w    = hard_power;
    cluster->overload.cfg.hard_current_ma = hard_current;
    elec_meas_overload_clamp(&cluster->overload.cfg);
}

static void elec_meas_overload_apply_attrs(
    electrical_measurement_cluster_t *cluster) {
    cluster->overload.cfg.power_limit_w     = cluster->overload_power_limit;
    cluster->overload.cfg.current_limit_ma  = cluster->overload_current_limit;
    cluster->overload.cfg.trip_delay_s      = cluster->overload_trip_delay;
    cluster->overload.cfg.overvoltage_cv    = cluster->overvoltage_warn;
    cluster->overload.cfg.undervoltage_cv   = cluster->undervoltage_warn;
    cluster->overload.cfg.reconnect_delay_s =
        cluster->overload_reconnect_delay;
    elec_meas_overload_clamp(&cluster->overload.cfg);
    elec_meas_overload_save(cluster);
    elec_meas_overload_mirror_to_attrs(cluster);
}

void electrical_measurement_cluster_set_protected_relay(
    electrical_measurement_cluster_t *cluster, void *relay_cluster) {
    if (cluster)
        cluster->protected_relay = relay_cluster;
}

void electrical_measurement_cluster_init(
    electrical_measurement_cluster_t *cluster, energy_meter_t *meter) {
    if (!cluster || !meter)
        return;

    memset(cluster, 0, sizeof(*cluster));
    cluster->meter            = meter;
    cluster->measurement_type = MEAS_TYPE_AC_ACTIVE | MEAS_TYPE_AC_REACTIVE |
                                MEAS_TYPE_AC_APPARENT | MEAS_TYPE_PHASE_A;
    cluster->ac_voltage_multiplier = 1;
    cluster->ac_voltage_divisor    = 100;
    cluster->ac_current_multiplier = 1;
    cluster->ac_current_divisor    = 1000;
    cluster->ac_power_multiplier   = 1;
    cluster->ac_power_divisor      = 1;

    overload_protection_init(&cluster->overload);
    elec_meas_overload_mirror_to_attrs(cluster);
}

void electrical_measurement_cluster_add_to_endpoint(
    electrical_measurement_cluster_t *cluster, hal_zigbee_endpoint *endpoint) {
    if (!cluster || !endpoint)
        return;

    SETUP_ATTR(0, ZCL_ATTR_ELEC_MEAS_MEASUREMENT_TYPE,
               ZCL_DATA_TYPE_BITMAP32, ATTR_READONLY,
               cluster->measurement_type);
    SETUP_ATTR(1, ZCL_ATTR_ELEC_MEAS_RMS_VOLTAGE,
               ZCL_DATA_TYPE_UINT16, ATTR_READONLY, cluster->rms_voltage);
    SETUP_ATTR(2, ZCL_ATTR_ELEC_MEAS_RMS_CURRENT,
               ZCL_DATA_TYPE_UINT16, ATTR_READONLY, cluster->rms_current);
    SETUP_ATTR(3, ZCL_ATTR_ELEC_MEAS_ACTIVE_POWER,
               ZCL_DATA_TYPE_INT16, ATTR_READONLY, cluster->active_power);
    SETUP_ATTR(4, ZCL_ATTR_ELEC_MEAS_AC_VOLTAGE_MULTIPLIER,
               ZCL_DATA_TYPE_UINT16, ATTR_READONLY,
               cluster->ac_voltage_multiplier);
    SETUP_ATTR(5, ZCL_ATTR_ELEC_MEAS_AC_VOLTAGE_DIVISOR,
               ZCL_DATA_TYPE_UINT16, ATTR_READONLY,
               cluster->ac_voltage_divisor);
    SETUP_ATTR(6, ZCL_ATTR_ELEC_MEAS_AC_CURRENT_MULTIPLIER,
               ZCL_DATA_TYPE_UINT16, ATTR_READONLY,
               cluster->ac_current_multiplier);
    SETUP_ATTR(7, ZCL_ATTR_ELEC_MEAS_AC_CURRENT_DIVISOR,
               ZCL_DATA_TYPE_UINT16, ATTR_READONLY,
               cluster->ac_current_divisor);
    SETUP_ATTR(8, ZCL_ATTR_ELEC_MEAS_AC_POWER_MULTIPLIER,
               ZCL_DATA_TYPE_UINT16, ATTR_READONLY,
               cluster->ac_power_multiplier);
    SETUP_ATTR(9, ZCL_ATTR_ELEC_MEAS_AC_POWER_DIVISOR,
               ZCL_DATA_TYPE_UINT16, ATTR_READONLY,
               cluster->ac_power_divisor);
    SETUP_ATTR(10, ZCL_ATTR_ELEC_MEAS_CUST_FREQUENCY_CF,
               ZCL_DATA_TYPE_UINT32, ATTR_READONLY, cluster->freq_cf);
    SETUP_ATTR(11, ZCL_ATTR_ELEC_MEAS_CUST_FREQUENCY_CF1,
               ZCL_DATA_TYPE_UINT32, ATTR_READONLY, cluster->freq_cf1);
    SETUP_ATTR(12, ZCL_ATTR_ELEC_MEAS_CUST_FREQUENCY_SEL_STATE,
               ZCL_DATA_TYPE_UINT8, ATTR_READONLY, cluster->sel_state);
    SETUP_ATTR(13, ZCL_ATTR_ELEC_MEAS_CUST_CALIBRATE_VOLTAGE,
               ZCL_DATA_TYPE_UINT16, ATTR_WRITABLE,
               cluster->calibrate_voltage);
    SETUP_ATTR(14, ZCL_ATTR_ELEC_MEAS_CUST_CALIBRATE_CURRENT,
               ZCL_DATA_TYPE_UINT16, ATTR_WRITABLE,
               cluster->calibrate_current);
    SETUP_ATTR(15, ZCL_ATTR_ELEC_MEAS_CUST_CALIBRATE_POWER,
               ZCL_DATA_TYPE_UINT16, ATTR_WRITABLE,
               cluster->calibrate_power);
    SETUP_ATTR(16, ZCL_ATTR_ELEC_MEAS_CUST_CALIBRATION_VALUES,
               ZCL_DATA_TYPE_CHAR_STR, ATTR_WRITABLE,
               cluster->calibration_values);
    cluster->attr_infos[16].write_max_size =
        (uint16_t)(1u + ELEC_MEAS_CALIBRATION_STR_APP_MAX);
    SETUP_ATTR(17, ZCL_ATTR_ELEC_MEAS_CUST_OVERLOAD_POWER_LIMIT,
               ZCL_DATA_TYPE_UINT16, ATTR_WRITABLE,
               cluster->overload_power_limit);
    SETUP_ATTR(18, ZCL_ATTR_ELEC_MEAS_CUST_OVERLOAD_CURRENT_LIMIT,
               ZCL_DATA_TYPE_UINT16, ATTR_WRITABLE,
               cluster->overload_current_limit);
    SETUP_ATTR(19, ZCL_ATTR_ELEC_MEAS_CUST_OVERLOAD_TRIP_DELAY,
               ZCL_DATA_TYPE_UINT16, ATTR_WRITABLE,
               cluster->overload_trip_delay);
    SETUP_ATTR(20, ZCL_ATTR_ELEC_MEAS_CUST_OVERVOLTAGE_WARN,
               ZCL_DATA_TYPE_UINT16, ATTR_WRITABLE,
               cluster->overvoltage_warn);
    SETUP_ATTR(21, ZCL_ATTR_ELEC_MEAS_CUST_UNDERVOLTAGE_WARN,
               ZCL_DATA_TYPE_UINT16, ATTR_WRITABLE,
               cluster->undervoltage_warn);
    SETUP_ATTR(22, ZCL_ATTR_ELEC_MEAS_CUST_OVERLOAD_RECONNECT_DELAY,
               ZCL_DATA_TYPE_UINT16, ATTR_WRITABLE,
               cluster->overload_reconnect_delay);
    SETUP_ATTR(23, ZCL_ATTR_ELEC_MEAS_CUST_OVERLOAD_ALARM,
               ZCL_DATA_TYPE_ENUM8, ATTR_WRITABLE,
               cluster->overload_alarm);
    SETUP_ATTR(24, ZCL_ATTR_ELEC_MEAS_APPARENT_POWER,
               ZCL_DATA_TYPE_UINT16, ATTR_READONLY,
               cluster->apparent_power);
    SETUP_ATTR(25, ZCL_ATTR_ELEC_MEAS_REACTIVE_POWER,
               ZCL_DATA_TYPE_INT16, ATTR_READONLY,
               cluster->reactive_power);
    SETUP_ATTR(26, ZCL_ATTR_ELEC_MEAS_POWER_FACTOR,
               ZCL_DATA_TYPE_INT8, ATTR_READONLY,
               cluster->power_factor);

    endpoint->clusters[endpoint->cluster_count].cluster_id =
        ZCL_CLUSTER_ELECTRICAL_MEASUREMENT;
    endpoint->clusters[endpoint->cluster_count].attribute_count = 27;
    endpoint->clusters[endpoint->cluster_count].attributes      = cluster->attr_infos;
    endpoint->clusters[endpoint->cluster_count].is_server       = 1;
    endpoint->cluster_count++;
    cluster->endpoint = endpoint->endpoint;
    g_elec_cluster    = cluster;

    electrical_measurement_cluster_load_calibration(cluster);
    elec_meas_refresh_calibration_values(cluster);
    elec_meas_overload_load(cluster);
    elec_meas_overload_mirror_to_attrs(cluster);
}

void electrical_measurement_cluster_load_calibration(
    electrical_measurement_cluster_t *cluster) {
    if (!cluster || !cluster->meter)
        return;

    elec_meas_cal_nv_t nv;
    if (hal_nvm_read(NV_ITEM_ENERGY_CALIBRATION, sizeof(nv), (uint8_t *)&nv) !=
        HAL_NVM_SUCCESS || nv.magic != ELEC_MEAS_CAL_NV_MAGIC) {
        return;
    }

    energy_meter_set_calibration(cluster->meter, nv.voltage_multiplier,
                                 nv.current_multiplier, nv.power_multiplier);
    printf("ElecMeas: restored calibration V=%u A=%u W=%u\r\n",
           nv.voltage_multiplier, nv.current_multiplier,
           nv.power_multiplier);
}

/* Explicit owner reset of a trip or lockout. The relay state stays OFF until
 * a separate ON command; only an always-on contact is energized again here. */
static void elec_meas_protection_reset(
    electrical_measurement_cluster_t *cluster) {
    zigbee_relay_cluster *relay =
        (zigbee_relay_cluster *)cluster->protected_relay;

    if (!relay || !relay->protection_tripped)
        return;

    overload_protection_reset(&cluster->overload);
    relay->protection_off_requested = 1;
    relay_cluster_protection_rearm(relay);
#ifdef BSEED_INCIDENT_JOURNAL
    incident_journal_record(
        hal_millis(), INCIDENT_TYPE_PROTECTION_REARM,
        INCIDENT_ORIGIN_ZIGBEE_ATTR,
        incident_pack_relay_state(relay->relay->on,
                                  relay_cluster_is_physically_on(relay), 0u,
                                  0u, relay->physical_relay_mode),
        0u);
#endif
}

void electrical_measurement_cluster_callback_attr_write_trampoline(
    uint8_t endpoint, uint16_t attribute_id) {
    electrical_measurement_cluster_t *cluster = g_elec_cluster;

    if (!cluster || cluster->endpoint != endpoint || !cluster->meter)
        return;

    int calibrated = -1;
    switch (attribute_id) {
    case ZCL_ATTR_ELEC_MEAS_CUST_CALIBRATE_VOLTAGE:
        calibrated = energy_meter_calibrate(cluster->meter,
                                            ENERGY_METER_CHANNEL_VOLTAGE,
                                            cluster->calibrate_voltage);
        cluster->calibrate_voltage = 0;
        break;
    case ZCL_ATTR_ELEC_MEAS_CUST_CALIBRATE_CURRENT:
        calibrated = energy_meter_calibrate(cluster->meter,
                                            ENERGY_METER_CHANNEL_CURRENT,
                                            cluster->calibrate_current);
        cluster->calibrate_current = 0;
        break;
    case ZCL_ATTR_ELEC_MEAS_CUST_CALIBRATE_POWER:
        calibrated = energy_meter_calibrate(cluster->meter,
                                            ENERGY_METER_CHANNEL_POWER,
                                            cluster->calibrate_power);
        cluster->calibrate_power = 0;
        break;
    case ZCL_ATTR_ELEC_MEAS_CUST_CALIBRATION_VALUES:
        if (cluster->calibration_values.len >
            ELEC_MEAS_CALIBRATION_STR_APP_MAX) {
            elec_meas_refresh_calibration_values(cluster);
            return;
        }
        elec_meas_apply_calibration_values(cluster);
        elec_meas_refresh_calibration_values(cluster);
#ifdef BSEED_INCIDENT_JOURNAL
        incident_journal_record(
            hal_millis(), INCIDENT_TYPE_CONFIG_CHANGED,
            INCIDENT_ORIGIN_ZIGBEE_ATTR, 0u,
            (0x0Bu << 24) | ((uint32_t)(attribute_id & 0xFFu) << 16));
#endif
        return;

    case ZCL_ATTR_ELEC_MEAS_CUST_OVERLOAD_POWER_LIMIT:
    case ZCL_ATTR_ELEC_MEAS_CUST_OVERLOAD_CURRENT_LIMIT:
    case ZCL_ATTR_ELEC_MEAS_CUST_OVERLOAD_TRIP_DELAY:
    case ZCL_ATTR_ELEC_MEAS_CUST_OVERVOLTAGE_WARN:
    case ZCL_ATTR_ELEC_MEAS_CUST_UNDERVOLTAGE_WARN:
    case ZCL_ATTR_ELEC_MEAS_CUST_OVERLOAD_RECONNECT_DELAY:
        elec_meas_overload_apply_attrs(cluster);
#ifdef BSEED_INCIDENT_JOURNAL
        {
            uint16_t val =
                attribute_id == ZCL_ATTR_ELEC_MEAS_CUST_OVERLOAD_POWER_LIMIT
                ? cluster->overload_power_limit
                : attribute_id == ZCL_ATTR_ELEC_MEAS_CUST_OVERLOAD_CURRENT_LIMIT
                ? cluster->overload_current_limit
                : attribute_id == ZCL_ATTR_ELEC_MEAS_CUST_OVERLOAD_TRIP_DELAY
                ? cluster->overload_trip_delay
                : attribute_id == ZCL_ATTR_ELEC_MEAS_CUST_OVERVOLTAGE_WARN
                ? cluster->overvoltage_warn
                : attribute_id == ZCL_ATTR_ELEC_MEAS_CUST_UNDERVOLTAGE_WARN
                ? cluster->undervoltage_warn
                : cluster->overload_reconnect_delay;
            incident_journal_record(
                hal_millis(), INCIDENT_TYPE_CONFIG_CHANGED,
                INCIDENT_ORIGIN_ZIGBEE_ATTR, 0u,
                (0x0Bu << 24) | ((uint32_t)(attribute_id & 0xFFu) << 16) |
                (uint32_t)val);
        }
#endif
        return;

    case ZCL_ATTR_ELEC_MEAS_CUST_OVERLOAD_ALARM:
        if (cluster->overload_alarm == OVERLOAD_ALARM_NONE)
            elec_meas_protection_reset(cluster);
        /* Any other value is not a command: show the real alarm again. */
        cluster->overload_alarm = (uint8_t)cluster->overload.alarm;
        hal_zigbee_notify_attribute_changed(
            cluster->endpoint, ZCL_CLUSTER_ELECTRICAL_MEASUREMENT,
            ZCL_ATTR_ELEC_MEAS_CUST_OVERLOAD_ALARM);
        return;

    default:
        return;
    }

    if (calibrated == 0) {
        elec_meas_save_calibration(cluster);
        elec_meas_refresh_calibration_values(cluster);
    }
}

void electrical_measurement_cluster_update(
    electrical_measurement_cluster_t *cluster) {
    if (!cluster || !cluster->meter)
        return;

    energy_meter_data_t data;
    memset(&data, 0, sizeof(data));
    energy_meter_get_data(cluster->meter, &data);
    if (data.valid) {
        cluster->rms_voltage  = data.voltage;
        cluster->rms_current  = data.current;
        cluster->active_power = data.power;
        cluster->freq_cf      = data.freq_cf;
        cluster->freq_cf1     = data.freq_cf1;
        cluster->sel_state    = data.sel_state;
        elec_meas_derive_power(data.voltage, data.current, data.power,
                               &cluster->apparent_power,
                               &cluster->reactive_power,
                               &cluster->power_factor);
    }

#ifdef BSEED_INCIDENT_JOURNAL
    {
        uint32_t now_ms             = hal_millis();
        zigbee_relay_cluster *relay =
            (zigbee_relay_cluster *)cluster->protected_relay;
        uint8_t joined =
            hal_zigbee_get_network_status() == HAL_ZIGBEE_NETWORK_JOINED ? 1u : 0u;
        uint8_t v_stale = 1u;
        uint8_t i_stale = 1u;
#ifdef BSEED_PM_B28WRPVX
        if (data.voltage_fresh &&
            (uint32_t)(now_ms - data.voltage_sample_ms) < 40000u) {
            v_stale = 0u;
        }
        if (data.current_fresh &&
            (uint32_t)(now_ms - data.current_sample_ms) < 40000u) {
            i_stale = 0u;
        }
#endif
        incident_journal_set_context(joined, data.valid, v_stale, i_stale,
                                     cluster->rms_voltage,
                                     cluster->rms_current,
                                     cluster->active_power);
        /* Even a rejected CF1 sample can coincide with a hard power trip. */
        elec_meas_run_overload_protection(cluster, &data);
        now_ms = hal_millis();
        uint8_t rs = relay && relay->relay
                     ? incident_pack_relay_state(
            relay->relay->on,
            relay_cluster_is_physically_on(relay),
            relay->protection_tripped, 0u,
            relay->physical_relay_mode)
                     : 0u;
        if (data.valid) {
            if (cluster->meter_seen_valid && !cluster->prev_meter_valid) {
                incident_journal_record(now_ms, INCIDENT_TYPE_METER_STALL,
                                        INCIDENT_ORIGIN_METER, rs, 1u);
            }
            cluster->meter_seen_valid = 1u;
        } else if (cluster->prev_meter_valid) {
            incident_journal_record(now_ms, INCIDENT_TYPE_METER_STALL,
                                    INCIDENT_ORIGIN_METER, rs, 0u);
        }
        cluster->prev_meter_valid = data.valid;
#ifdef BSEED_PM_B28WRPVX
        if (data.valid &&
            (data.cf_rejected != 0u || data.cf1_rejected != 0u) &&
            data.power_sample_ms != cluster->last_rej_sample_ms) {
            cluster->last_rej_sample_ms = data.power_sample_ms;
            uint8_t ch_mask = (data.cf_rejected ? 1u : 0u) |
                              (data.cf1_rejected ? 2u : 0u);
            uint32_t raw_cnt = data.cf_rejected ? data.cf_rejected
                                                : data.cf1_rejected;
            incident_journal_record(now_ms, INCIDENT_TYPE_METER_SATURATED,
                                    (incident_origin_t)ch_mask, rs, raw_cnt);
        }
        if (relay && !relay_cluster_is_physically_on(relay) && data.valid &&
            data.current_fresh && !cluster->current_dirty_from_trip) {
            if (data.current_sample_ms != cluster->last_unexp_i_sample_ms) {
                cluster->last_unexp_i_sample_ms = data.current_sample_ms;
                if (data.current >= 300u) {
                    if (cluster->unexp_i_streak < 255u) {
                        cluster->unexp_i_streak++;
                    }
                    if (cluster->unexp_i_streak >= 2u &&
                        !cluster->unexp_i_logged) {
                        cluster->unexp_i_logged = 1u;
                        incident_journal_record(
                            now_ms, INCIDENT_TYPE_UNEXPECTED_CURRENT,
                            INCIDENT_ORIGIN_METER, rs,
                            (uint32_t)cluster->unexp_i_streak);
                    }
                } else if (data.current < 150u) {
                    cluster->unexp_i_streak = 0u;
                    cluster->unexp_i_logged = 0u;
                }
            }
        } else {
            cluster->unexp_i_streak = 0u;
            cluster->unexp_i_logged = 0u;
        }
#endif
    }
#else
    elec_meas_run_overload_protection(cluster, &data);
#endif
}

static void elec_meas_run_overload_protection(
    electrical_measurement_cluster_t *cluster,
    const energy_meter_data_t *data) {
    zigbee_relay_cluster *relay =
        (zigbee_relay_cluster *)cluster->protected_relay;

    if (!relay || !data->valid)
        return;

    int32_t  power      = energy_meter_get_instant_power(cluster->meter);
    uint8_t  energized  = relay_cluster_is_physically_on(relay);
    uint32_t now_ms     = hal_millis();
    uint16_t current_ma = data->current;

#ifdef BSEED_PM_B28WRPVX
    if (cluster->current_dirty_from_trip) {
        if (data->current_fresh &&
            (int32_t)(data->current_sample_ms - cluster->last_trip_ms) >=
            (int32_t)5000) {
            cluster->current_dirty_from_trip = 0;
        } else if (energized) {
            current_ma = 0;
        }
    }
#endif

    overload_action_t action = overload_protection_check(
        &cluster->overload, now_ms, data->voltage, current_ma,
        power, energized, relay->startup_mode);

    if (action == OVERLOAD_ACTION_TURN_OFF && energized) {
        relay_cluster_protection_trip(relay);
#ifdef BSEED_PM_B28WRPVX
        if (data->current_fresh) {
            cluster->current_dirty_from_trip = 1;
            cluster->last_trip_ms            = now_ms;
        }
#endif
#ifdef BSEED_INCIDENT_JOURNAL
        {
            uint8_t rs = incident_pack_relay_state(
                relay->relay->on, 0u, 1u, 0u, relay->physical_relay_mode);
            const overload_config_t *cfg = &cluster->overload.cfg;
            uint16_t limit = 0u;
            switch ((overload_alarm_t)cluster->overload.trip_reason) {
            case OVERLOAD_ALARM_POWER:
                limit = cfg->power_limit_w;
                break;
            case OVERLOAD_ALARM_CURRENT:
                limit = cfg->current_limit_ma;
                break;
            case OVERLOAD_ALARM_PEAK:
                limit = cfg->hard_power_w && power >= cfg->hard_power_w
                        ? cfg->hard_power_w : cfg->hard_current_ma;
                break;
            default:
                break;
            }
            uint32_t trip_aux =
                (uint32_t)cluster->overload.alarm |
                ((uint32_t)cluster->overload.retry_count << 8) |
                ((uint32_t)limit << 16);
            incident_journal_set_trip_power(power);
            incident_journal_record(now_ms, INCIDENT_TYPE_PROTECTION_TRIP,
                                    INCIDENT_ORIGIN_PROTECTION, rs, trip_aux);
            if (cluster->overload.locked_out) {
                incident_journal_record(
                    now_ms, INCIDENT_TYPE_PROTECTION_LOCKOUT,
                    INCIDENT_ORIGIN_PROTECTION, rs, trip_aux);
            }
        }
#endif
    } else if (action == OVERLOAD_ACTION_TURN_ON && !energized) {
        relay_cluster_protection_rearm(relay);
#ifdef BSEED_INCIDENT_JOURNAL
        {
            uint8_t rs = incident_pack_relay_state(
                relay->relay->on, relay_cluster_is_physically_on(relay),
                relay->protection_tripped, relay->relay->on,
                relay->physical_relay_mode);
            uint32_t rearm_aux =
                (uint32_t)cluster->overload.retry_count |
                ((uint32_t)cluster->overload.cfg.reconnect_delay_s << 8);
            incident_journal_record(now_ms, INCIDENT_TYPE_PROTECTION_REARM,
                                    INCIDENT_ORIGIN_PROTECTION, rs, rearm_aux);
        }
#endif
    }

    if (cluster->overload_alarm != (uint8_t)cluster->overload.alarm) {
#ifdef BSEED_INCIDENT_JOURNAL
        uint8_t prev_alarm = cluster->overload_alarm;
#endif
        cluster->overload_alarm = (uint8_t)cluster->overload.alarm;
        hal_zigbee_notify_attribute_changed(
            cluster->endpoint, ZCL_CLUSTER_ELECTRICAL_MEASUREMENT,
            ZCL_ATTR_ELEC_MEAS_CUST_OVERLOAD_ALARM);
#ifdef BSEED_INCIDENT_JOURNAL
        {
            uint8_t cur_phys = relay_cluster_is_physically_on(relay);
            uint8_t rs       = incident_pack_relay_state(
                relay->relay->on, cur_phys, relay->protection_tripped,
                cur_phys, relay->physical_relay_mode);
            uint8_t na = cluster->overload_alarm;
            if (na == OVERLOAD_ALARM_VOLTAGE_HIGH ||
                na == OVERLOAD_ALARM_VOLTAGE_LOW ||
                prev_alarm == OVERLOAD_ALARM_VOLTAGE_HIGH ||
                prev_alarm == OVERLOAD_ALARM_VOLTAGE_LOW) {
                uint16_t thr = (na == OVERLOAD_ALARM_VOLTAGE_HIGH ||
                                (na != OVERLOAD_ALARM_VOLTAGE_LOW &&
                                 prev_alarm == OVERLOAD_ALARM_VOLTAGE_HIGH))
                               ? cluster->overload.cfg.overvoltage_cv
                               : cluster->overload.cfg.undervoltage_cv;
                incident_journal_record(
                    now_ms, INCIDENT_TYPE_VOLTAGE_ANOMALY,
                    INCIDENT_ORIGIN_PROTECTION, rs,
                    (uint32_t)na | ((uint32_t)prev_alarm << 8) |
                    ((uint32_t)thr << 16));
            } else if (na == OVERLOAD_ALARM_POWER ||
                       na == OVERLOAD_ALARM_CURRENT) {
                uint16_t lim = na == OVERLOAD_ALARM_POWER
                               ? cluster->overload.cfg.power_limit_w
                               : cluster->overload.cfg.current_limit_ma;
                incident_journal_record(
                    now_ms, INCIDENT_TYPE_PROTECTION_ALARM,
                    INCIDENT_ORIGIN_PROTECTION, rs,
                    (uint32_t)na |
                    ((uint32_t)cluster->overload.retry_count << 8) |
                    ((uint32_t)lim << 16));
            }
        }
#endif
    }
}

void electrical_measurement_cluster_report(
    electrical_measurement_cluster_t *cluster) {
    (void)cluster;
}
