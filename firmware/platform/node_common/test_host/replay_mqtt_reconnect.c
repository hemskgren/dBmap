/* Sequential callback replay. No ESP-IDF, sockets, or live targets. */
#include <errno.h>
#include <stdio.h>
#include <string.h>

#include "sp_backoff.h"
#include "sp_connectivity_stage3.h"
#include "sp_mqtt_progress.h"
#include "sp_net_dispatch.h"
#include "sdkconfig.h"

typedef int esp_err_t;
typedef int esp_event_base_t;
typedef struct {
    int error_type;
    int connect_return_code;
    int esp_tls_last_esp_err;
    int esp_tls_stack_err;
    int esp_tls_cert_verify_flags;
    int esp_transport_sock_errno;
} fake_mqtt_error_t;
typedef struct {
    const fake_mqtt_error_t *error_handle;
    int topic_len, data_len, msg_id;
    const char *topic, *data;
} fake_mqtt_event_t;
typedef fake_mqtt_event_t *esp_mqtt_event_handle_t;

enum { MQTT_EVENT_BEFORE_CONNECT, MQTT_EVENT_CONNECTED, MQTT_EVENT_DISCONNECTED, MQTT_EVENT_ERROR,
       MQTT_EVENT_DATA, MQTT_EVENT_PUBLISHED, PUBACK_BIT = 1 };
typedef void (*esp_timer_cb_t)(void *);
typedef struct {
    esp_timer_cb_t callback;
    const char *name;
} esp_timer_create_args_t;
typedef struct {
    esp_timer_cb_t callback;
    int64_t due;
} fake_timer_t;
typedef fake_timer_t *esp_timer_handle_t;

enum {
    ESP_OK,
    ESP_ERR_INVALID_STATE,
    SP_CONN_FAIL_MQTT_WATCHDOG_TIMER,
    SP_CONN_FAIL_MQTT_RECONNECT_TIMER,
    SP_CONN_FAIL_MQTT_PROGRESS_TIMER,
    SP_CONN_FAIL_MQTT_STABLE_TIMER,
    MQTT_CONNECT_WATCHDOG_MS = 30000,
    MQTT_RECONNECT_ESCALATE_AFTER = 3,
    SP_CONN_TIMER_RETRY_MIN_MS = 1000,
};

#define ESP_LOGW(tag, ...) do { if (false) fprintf(stderr, __VA_ARGS__); } while (0)
#define ESP_LOGI ESP_LOGW

static const char *TAG __attribute__((unused)) = "sp_mqtt";
static int64_t clock_ms;
static unsigned attempts, api_calls, failures, disconnects, pending, verified;
static sp_net_op_t deferred_op;
static int64_t deferred_due_ms;
static bool ota, wifi_ip, init_fails, api_fails, callbacks_before_api_returns;
static bool s_connected, s_force_stop_start, s_recreate_active, s_session_verified;
static int64_t s_retry_due_ms, s_watchdog_due_ms;
static unsigned s_attempt;
static bool s_wifi_has_ip;
static sp_conn_s3_sm_t s_s3;
static int client;
static void *s_mqtt_mu;
static int *s_client;
static sp_backoff_t s_backoff;
static sp_mqtt_progress_t s_progress;
static void (*s_cmd)(const char *, int, void *);
static void *s_ctx, *s_pub_events;
static int s_wait_msg_id;
static struct { struct { const char *command; } topics; } *s_cfg;
static fake_timer_t timers[8];
static esp_timer_handle_t s_reconnect_timer, s_connect_watchdog;
static esp_timer_handle_t s_stable_timer, s_progress_timer;

static void reconnect_timer_cb(void *arg);
static void connect_watchdog_cb(void *arg);
static void progress_timer_cb(void *arg);
static void schedule_reconnect(void);
static void mqtt_event(void *arg, esp_event_base_t base, int32_t event_id, void *data);

/* Deliberately fail on recursive acquisition: the firmware mutex is non-recursive. */
static bool locked;
#define portENTER_CRITICAL(lock) ((void)0)
#define portEXIT_CRITICAL(lock) ((void)0)

static int64_t now_ms(void) { return clock_ms; }
static uint32_t mqtt_rand32(void) { return 0; }
static void mqtt_lock(void) { if (locked || s_mqtt_mu == NULL) __builtin_trap(); locked = true; }
static void mqtt_unlock(void) { if (!locked) __builtin_trap(); locked = false; }
static void sp_diag_note_mqtt_connect_attempt(void) { ++attempts; }
static void sp_diag_note_mqtt_connect_failure(void) { ++failures; }
static void sp_diag_note_mqtt_disconnect(void) { ++disconnects; }
static void sp_diag_note_mqtt_reconnect(void) {}
static bool sp_lifecycle_ota_reboot_pending(void) { return ota; }
static bool sp_wifi_has_ip(void) { return wifi_ip; }
static void sp_connectivity_note_mqtt_connected(bool connected) { (void)connected; }
static void sp_connectivity_note_timer_arm_failed(int reason) { (void)reason; }
static void sp_connectivity_note_timer_arm_ok(void) {}
void sp_net_dispatch_post(sp_net_op_t op) { pending |= 1U << op; }
void sp_net_dispatch_post_after(sp_net_op_t op, uint32_t delay)
{
    deferred_op = op;
    deferred_due_ms = now_ms() + delay;
}
static void progress_timer_cb(void *arg) { (void)arg; }
static esp_err_t esp_mqtt_client_reconnect(int *handle)
{
    (void)handle;
    ++api_calls;
    if (!api_fails || callbacks_before_api_returns) {
        mqtt_event(NULL, 0, MQTT_EVENT_BEFORE_CONNECT, NULL);
    }
    if (callbacks_before_api_returns) {
        mqtt_event(NULL, 0, MQTT_EVENT_DISCONNECTED, NULL);
    }
    return api_fails;
}
static esp_err_t esp_mqtt_client_start(int *handle) { return esp_mqtt_client_reconnect(handle); }
static void esp_mqtt_client_subscribe(int *handle, const char *topic, int qos)
{
    (void)handle;
    (void)topic;
    (void)qos;
}
static const char *esp_err_to_name(esp_err_t err) { (void)err; return "test error"; }
static esp_err_t mqtt_recreate(void) { ++api_calls; return 0; }
static void record_recreate_failure(esp_err_t err) { (void)err; }
static void sp_connectivity_note_mqtt_verified(void)
{
    ++verified;
    sp_conn_s3_on_mqtt_verified(&s_s3, now_ms());
}
static void xEventGroupSetBits(void *events, unsigned bits) { (void)events; (void)bits; }

static esp_err_t esp_timer_create(const esp_timer_create_args_t *args, esp_timer_handle_t *out)
{
    if (!init_fails) {
        for (size_t i = 0; i < sizeof(timers) / sizeof(*timers); ++i) {
            if (timers[i].callback == NULL) {
                timers[i].callback = args->callback;
                *out = &timers[i];
                return ESP_OK;
            }
        }
    }
    return 1;
}

static void esp_timer_stop(esp_timer_handle_t timer) { timer->due = 0; }
static void esp_timer_delete(esp_timer_handle_t timer) { *timer = (fake_timer_t){0}; }
static esp_err_t esp_timer_start_once(esp_timer_handle_t timer, uint64_t delay)
{
    timer->due = clock_ms + (int64_t)(delay / 1000);
    return ESP_OK;
}

#include "mqtt_replay_slice.h"

static void reset(void)
{
    memset(timers, 0, sizeof(timers));
    s_reconnect_timer = s_stable_timer = s_connect_watchdog = s_progress_timer = NULL;
    clock_ms = 100;
    attempts = failures = disconnects = pending = verified = api_calls = s_attempt = 0;
    s_retry_due_ms = s_watchdog_due_ms = 0;
    deferred_due_ms = 0;
    s_client = &client;
    s_mqtt_mu = &client;
    s_connected = wifi_ip = true;
    ota = init_fails = api_fails = callbacks_before_api_returns = false;
    s_session_verified = s_force_stop_start = s_recreate_active = false;
    locked = s_wifi_has_ip = false;
    sp_backoff_config_t config;
    sp_backoff_config_mqtt(&config);
    config.jitter_percent = 0;
    sp_backoff_init(&s_backoff, &config);
    sp_mqtt_progress_init(&s_progress);
    sp_conn_s3_sm_init(&s_s3);
}

static bool retry_armed(void)
{
    return s_reconnect_timer != NULL && s_reconnect_timer->due > clock_ms;
}

static void fire(esp_timer_handle_t timer)
{
    if (timer != NULL && timer->due != 0) {
        if (clock_ms < timer->due) {
            clock_ms = timer->due;
        }
        timer->due = 0; /* A one-shot stops being active and remains allocated. */
        timer->callback(NULL);
    }
}

static void drain_reconnect(void)
{
    if ((pending & (1U << SP_NET_OP_MQTT_RECONNECT)) != 0) {
        pending &= ~(1U << SP_NET_OP_MQTT_RECONNECT);
        try_reconnect();
    }
}

static void begin_retry(void)
{
    on_disconnected();
    fire(s_reconnect_timer);
    drain_reconnect();
}

static bool failed_attempt_rearms(uint32_t outcome_delay_ms, const fake_mqtt_error_t *error)
{
    begin_retry();
    if (attempts != 1 || !sp_backoff_is_in_flight(&s_backoff)) {
        return false;
    }
    clock_ms += outcome_delay_ms;
    fake_mqtt_event_t event = {.error_handle = error};
    mqtt_event(NULL, 0, MQTT_EVENT_ERROR, &event);
    mqtt_event(NULL, 0, MQTT_EVENT_DISCONNECTED, NULL);
    sp_mqtt_request_reconnect();
    if (!retry_armed() || failures != 1 || disconnects != 1) {
        return false;
    }
    int64_t next_due = s_reconnect_timer->due;
    on_disconnected();
    return failures == 1 && retry_armed() && s_reconnect_timer->due == next_due;
}

static bool delayed_transport_failure(void)
{
    const fake_mqtt_error_t error = {.esp_tls_last_esp_err = 0x8004};
    return failed_attempt_rearms(18370, &error);
}

static bool immediate_transport_refusal(void)
{
    const fake_mqtt_error_t error = {.esp_tls_last_esp_err = 0x8004,
                                     .esp_transport_sock_errno = ECONNREFUSED};
    return failed_attempt_rearms(1, &error);
}

static bool connack_refusal(void)
{
    const fake_mqtt_error_t error = {.connect_return_code = 5};
    return failed_attempt_rearms(1, &error);
}

static bool duplicate_before_retry(void)
{
    on_disconnected();
    if (!retry_armed()) {
        return false;
    }
    int64_t next_due = s_reconnect_timer->due;
    on_disconnected();
    return failures == 0 && disconnects == 1 && retry_armed()
        && s_reconnect_timer->due == next_due;
}

static bool synchronous_api_failure(void)
{
    api_fails = true;
    begin_retry();
    return api_calls == 1 && attempts == 0 && failures == 1 && retry_armed();
}

static bool callback_before_api_error_returns(void)
{
    api_fails = true;
    callbacks_before_api_returns = true;
    begin_retry();
    return api_calls == 1 && attempts == 1 && failures == 1 && retry_armed();
}

static bool no_ip_defers(void)
{
    wifi_ip = false;
    begin_retry();
    if (attempts != 0 || !retry_armed()) {
        return false;
    }
    wifi_ip = true;
    fire(s_reconnect_timer);
    drain_reconnect();
    return attempts == 1 && sp_backoff_is_in_flight(&s_backoff);
}

static bool stale_watchdog_after_disconnect(void)
{
    begin_retry();
    fire(s_connect_watchdog);
    on_disconnected();
    /* The callback posted a bit before the disconnect cleared the in-flight attempt. */
    unsigned previous_failures = failures;
    if ((pending & (1U << SP_NET_OP_MQTT_WATCHDOG)) == 0) {
        return false;
    }
    mqtt_on_connect_watchdog();
    return failures == previous_failures && !s_force_stop_start;
}

static bool stale_watchdog_after_next_attempt(void)
{
    begin_retry();
    esp_timer_handle_t watchdog = s_connect_watchdog;
    fire(watchdog);
    on_disconnected();
    fire(s_reconnect_timer);
    drain_reconnect();
    int64_t due = s_watchdog_due_ms;
    mqtt_on_connect_watchdog();
    return attempts == 2 && failures == 1 && s_connect_watchdog == watchdog
        && due > clock_ms && due == s_watchdog_due_ms && !s_force_stop_start;
}

static bool watchdog_fallback_keeps_deadline(void)
{
    on_disconnected();
    init_fails = true;
    fire(s_reconnect_timer);
    drain_reconnect();
    if (attempts != 1 || deferred_op != SP_NET_OP_MQTT_WATCHDOG
        || deferred_due_ms != s_watchdog_due_ms || deferred_due_ms <= clock_ms) {
        return false;
    }
    mqtt_on_connect_watchdog(); /* An early supervisor wake cannot time out the attempt. */
    if (failures != 0) {
        return false;
    }
    clock_ms = deferred_due_ms;
    mqtt_on_connect_watchdog();
    return failures == 1 && s_force_stop_start && s_watchdog_due_ms == 0 && retry_armed();
}

static bool watchdog_after_connect_is_ignored(void)
{
    begin_retry();
    fire(s_connect_watchdog);
    mqtt_event(NULL, 0, MQTT_EVENT_CONNECTED, NULL);
    mqtt_on_connect_watchdog();
    return failures == 0 && s_connected && s_retry_due_ms == 0
        && s_watchdog_due_ms == 0 && s_connect_watchdog == NULL;
}

static bool stage3_ip_wakes_recovery(void)
{
    wifi_ip = false;
    on_disconnected();
    sp_conn_s3_note_begin(&s_s3, now_ms());
    sp_conn_s3_on_stop_ok(&s_s3, now_ms());
    sp_conn_s3_on_start_ok(&s_s3, now_ms());
    sp_conn_s3_on_connect_started(&s_s3, now_ms());
    s3_on_got_ip(s_s3.iface_generation);
    wifi_ip = true;
    sp_connectivity_note_wifi_has_ip(true);
    drain_reconnect(); /* Early wake must preserve backoff. */
    if (!s_wifi_has_ip || attempts != 0 || !retry_armed()) {
        return false;
    }
    clock_ms = s_retry_due_ms;
    sp_connectivity_note_wifi_has_ip(true);
    drain_reconnect(); /* GOT_IP suffices even before the timer post is drained. */
    if (attempts != 1) {
        return false;
    }
    fire(s_reconnect_timer);
    drain_reconnect();
    mqtt_event(NULL, 0, MQTT_EVENT_CONNECTED, NULL);
    if (verified != 0 || s_s3.phase != SP_CONN_S3_PHASE_WAIT_MQTT) {
        return false;
    }
    fake_mqtt_event_t data = {0};
    mqtt_event(NULL, 0, MQTT_EVENT_DATA, &data);
    return attempts == 1 && verified == 1 && s_session_verified
        && s_s3.last_result == SP_CONN_S3_RESULT_SUCCESS;
}

static bool startup_ip_can_arrive_before_mqtt(void)
{
    s_mqtt_mu = NULL;
    s_client = NULL;
    s_connected = false;
    sp_connectivity_note_wifi_has_ip(true);
    return s_wifi_has_ip && pending == 0;
}

static bool error_only_reaches_watchdog(void)
{
    begin_retry();
    fake_mqtt_event_t event = {0};
    mqtt_event(NULL, 0, MQTT_EVENT_ERROR, &event);
    if (failures != 0 || !sp_backoff_is_in_flight(&s_backoff)) {
        return false;
    }
    fire(s_connect_watchdog);
    if ((pending & (1U << SP_NET_OP_MQTT_WATCHDOG)) == 0) {
        return false;
    }
    mqtt_on_connect_watchdog();
    return failures == 1 && s_force_stop_start && retry_armed();
}

static bool ota_suppresses_queued_retry(void)
{
    on_disconnected();
    fire(s_reconnect_timer);
    ota = true;
    drain_reconnect();
    return attempts == 0;
}

int main(void)
{
    const struct { const char *name; bool (*run)(void); } cases[] = {
        {"delayed transport failure rearms exactly once", delayed_transport_failure},
        {"immediate transport refusal rearms exactly once", immediate_transport_refusal},
        {"CONNACK refusal rearms exactly once", connack_refusal},
        {"duplicate callback preserves pending retry", duplicate_before_retry},
        {"synchronous reconnect API failure rearms", synchronous_api_failure},
        {"callback and synchronous result count one failure", callback_before_api_error_returns},
        {"no IP defers and then resumes retry", no_ip_defers},
        {"stale watchdog does not fail a completed attempt twice", stale_watchdog_after_disconnect},
        {"stale watchdog cannot fail a newer attempt", stale_watchdog_after_next_attempt},
        {"watchdog timer failure preserves the deadline", watchdog_fallback_keeps_deadline},
        {"stale watchdog after CONNECTED is ignored", watchdog_after_connect_is_ignored},
        {"Stage 3 GOT_IP wakes MQTT and verified progress completes recovery", stage3_ip_wakes_recovery},
        {"GOT_IP before MQTT initialization is harmless", startup_ip_can_arrive_before_mqtt},
        {"ERROR alone reaches the connect watchdog", error_only_reaches_watchdog},
        {"OTA suppresses queued reconnect", ota_suppresses_queued_retry},
    };
    int failed = 0;
    for (size_t i = 0; i < sizeof(cases) / sizeof(*cases); ++i) {
        reset();
        bool passed = cases[i].run();
        printf("%s %s\n", passed ? "PASS" : "FAIL", cases[i].name);
        failed += !passed;
    }
    return failed != 0;
}
