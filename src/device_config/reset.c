#include "reset.h"
#include "app.h"
#include "hal/nvm.h"
#include "hal/printf_selector.h"
#include "hal/system.h"
#include "hal/tasks.h"
#ifdef BSEED_INCIDENT_JOURNAL
#include "base_components/incident_journal.h"
#endif
#include <stddef.h>
#include <stdint.h>

static hal_task_t reset_task;
static hal_task_t network_reset_task;
static uint8_t    reset_tasks_initialized;
static uint8_t    reboot_deferrals;
static uint8_t    network_reset_deferrals;

static void ensure_reset_tasks_initialized(void) {
    if (reset_tasks_initialized)
        return;

    hal_tasks_init(&reset_task);
    hal_tasks_init(&network_reset_task);
    reset_tasks_initialized = 1;
}

__attribute__((noreturn)) void reset_all() {
    printf("RESET ALL!\r\n");
    hal_nvm_clear_all();
    hal_factory_reset();
    hal_system_reset();
}

void reset_all_handler(void *arg) {
    reset_all();
}

/* A failed energy checkpoint defers a controlled reboot so the accumulated
 * total can still be saved. A persistent storage fault must not block OTA
 * apply, user resets or recovery reboots forever: after the bounded retry
 * window, proceed and accept loss of the interval since the last save. */
bool reboot_checkpoint_ready(uint8_t *deferrals) {
    if (app_prepare_reboot()) {
        *deferrals = 0;
        return true;
    }
    if (*deferrals >= REBOOT_CHECKPOINT_MAX_DEFERRALS) {
        printf("Checkpoint still failing; controlled reboot proceeds\r\n");
        *deferrals = 0;
        return true;
    }
    (*deferrals)++;
    return false;
}

void reboot_handler(void *arg) {
    (void)arg;
    if (!reboot_checkpoint_ready(&reboot_deferrals)) {
        hal_tasks_schedule(&reset_task, 5000);
        return;
    }
    hal_system_reset();
}

static void (*network_reset_done)(void);

static void network_reset_handler(void *arg) {
    (void)arg;
    if (!reboot_checkpoint_ready(&network_reset_deferrals)) {
        hal_tasks_schedule(&network_reset_task, 5000);
        return;
    }
    hal_factory_reset();
    if (network_reset_done != NULL)
        network_reset_done();
    schedule_reboot(DEFAULT_RESET_DELAY_MS);
}

void schedule_network_reset(uint16_t delay_ms) {
    schedule_network_reset_then(delay_ms, NULL);
}

void schedule_network_reset_then(uint16_t delay_ms, void (*after_reset)(void)) {
    ensure_reset_tasks_initialized();
#ifdef BSEED_INCIDENT_JOURNAL
    incident_journal_note_reboot_intent(INCIDENT_REBOOT_NETWORK_RESET, 0);
#endif
    network_reset_done         = after_reset;
    network_reset_task.handler = network_reset_handler;
    hal_tasks_schedule(&network_reset_task,
                       delay_ms != 0 ? delay_ms : DEFAULT_RESET_DELAY_MS);
}

void schedule_full_reset(uint16_t delay_ms) {
    ensure_reset_tasks_initialized();

    /* reset_task is shared intentionally: the newest reboot/full-reset request
     * replaces the previous pending action and its deadline. */
    reset_task.handler = reset_all_handler;
    hal_tasks_schedule(&reset_task,
                       delay_ms != 0 ? delay_ms : DEFAULT_RESET_DELAY_MS);
}

void schedule_reboot(uint16_t delay_ms) {
    ensure_reset_tasks_initialized();
    reset_task.handler = reboot_handler;
    hal_tasks_schedule(&reset_task,
                       delay_ms != 0 ? delay_ms : DEFAULT_RESET_DELAY_MS);
}
