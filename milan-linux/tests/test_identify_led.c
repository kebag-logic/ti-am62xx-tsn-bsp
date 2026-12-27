// SPDX-License-Identifier: Apache-2.0
// Include the real LED and worker implementations; redirect only sysfs discovery to a fixture.
#define _GNU_SOURCE
#include <assert.h>
#include <glob.h>
#include <limits.h>
#include <stdarg.h>
#include <stdlib.h>
#include <stdio.h>
#include <string.h>
#include <syslog.h>
static unsigned led_errors, tracing_led_errors, waiting, input_scans;
static void fixture_syslog(int priority, const char *format, ...)
{
    (void)priority;
    char line[PATH_MAX + 256];
    va_list ap;
    va_start(ap, format);
    vsnprintf(line, sizeof line, format, ap);
    va_end(ap);
    if (strstr(line, "LED3 unavailable") || strstr(line, "LED3 update failed")) ++led_errors;
    if (strstr(line, "LED4 unavailable")) ++tracing_led_errors;
    if (strstr(line, "waiting for")) ++waiting;
}
static const char *root;
static int fixture_glob(const char *pattern, int flags,
                        int (*err)(const char *, int), glob_t *g)
{
    char path[PATH_MAX];
    if (strncmp(pattern, "/sys/", 5) != 0) ++input_scans;
    assert(snprintf(path, sizeof path, "%s%s", root, pattern) < (int)sizeof path);
    return glob(path, flags, err, g);
}
static char *fixture_realpath(const char *name, char *resolved)
{
    char path[PATH_MAX];
    if (strncmp(name, "/sys/", 5) != 0) return realpath(name, resolved);
    assert(snprintf(path, sizeof path, "%s%s", root, name) < (int)sizeof path);
    return realpath(path, resolved);
}
#define syslog fixture_syslog
#define glob fixture_glob
#define realpath fixture_realpath
#include "../src/led.c"
#include "../src/identify.c"
#undef syslog
#undef glob
#undef realpath
int main(int argc, char **argv)
{
    assert(argc == 4);
    root = argv[1]; led_path = "auto";
    struct led l = {.place = &identify_led_place};
    int rc = led_find(&l, led_path);
    if (strcmp(argv[2], "missing") == 0) {
        assert(rc == -1);
        if (strcmp(argv[3], "none") == 0) {
            input_path = "auto";
            source = identify_source_find("pb2-identify");
            atomic_store(&stopping, false);
            atomic_store(&desired, false);
            pthread_t thread;
            assert(pthread_create(&thread, NULL, run, NULL) == 0);
            usleep(100000);
            atomic_store(&desired, true);
            usleep(2200000);
            atomic_store(&stopping, true);
            assert(pthread_join(thread, NULL) == 0);
            assert(led_errors == 1 && "FAIL: missing LED must log exactly once at startup");
            assert(tracing_led_errors == 1);
            // a key without a long press has nothing to do with LED4
            source = identify_source_find("tps65219-pwrbutton");
            atomic_store(&stopping, false);
            assert(pthread_create(&thread, NULL, run, NULL) == 0);
            usleep(300000);
            atomic_store(&stopping, true);
            assert(pthread_join(thread, NULL) == 0);
            assert(tracing_led_errors == 1 && "FAIL: the power key looks for LED4");
        }
        puts("PASS: no LED3, never select another indicator; missing LED diagnostic is not repeated"); return 0;
    }
    assert(rc == 0 && "FAIL: LED3 could not be resolved");
    assert(strcmp(strrchr(l.path, '/') + 1, argv[2]) == 0);
    led_open(&l, led_path, &identify_led_place);
    assert(l.present);
    led_follow(&l, &identify_look, 0);
    assert(l.shown == &identify_look);
    char value[128];
    assert(attribute(l.path, "trigger", value, sizeof value, false) == 0 && strcmp(value, "timer") == 0);
    assert(attribute(l.path, "delay_on", value, sizeof value, false) == 0 && strcmp(value, "126") == 0);
    assert(attribute(l.path, "delay_off", value, sizeof value, false) == 0 && strcmp(value, "126") == 0);
    led_follow(&l, NULL, 0);
    assert(l.shown == NULL && !l.saved);
    assert(attribute(l.path, "trigger", value, sizeof value, false) == 0 && strcmp(value, argv[3]) == 0);
    const char *key = strcmp(argv[3], "none") == 0 ? "brightness" : strcmp(argv[3], "timer") == 0 ? "delay_on" : "invert";
    const char *expected = strcmp(argv[3], "timer") == 0 ? "333" : "1";
    assert(attribute(l.path, key, value, sizeof value, false) == 0 && strcmp(value, expected) == 0);
    if (strcmp(argv[3], "timer") == 0)
        assert(attribute(l.path, "delay_off", value, sizeof value, false) == 0 && strcmp(value, "777") == 0);
    // an LED that is this program's alone, left blinking by a killed one: off,
    // and off again after the next look
    const struct led_place alone = {identify_led_place.name, identify_led_place.label, identify_led_place.node, true};
    struct led left;
    assert(put(l.path, "trigger", "none [timer] heartbeat") == 0 && put(l.path, "brightness", "1") == 0);
    led_open(&left, led_path, &alone);
    assert(attribute(l.path, "trigger", value, sizeof value, false) == 0 && strcmp(value, "none") == 0);
    assert(attribute(l.path, "brightness", value, sizeof value, false) == 0 && strcmp(value, "0") == 0);
    assert(put(l.path, "trigger", "[none] timer heartbeat") == 0);      // as sysfs shows it
    led_follow(&left, &identify_look, 0);
    led_follow(&left, NULL, 0);
    assert(attribute(l.path, "trigger", value, sizeof value, false) == 0 && strcmp(value, "none") == 0);
    assert(attribute(l.path, "brightness", value, sizeof value, false) == 0 && strcmp(value, "0") == 0);
    puts("PASS: an LED of this program alone, left blinking, is put off at the open");
    if (strcmp(argv[3], "heartbeat") == 0) {
        // -B none, a board without an identify key (SK-AM62B-P1): AVDECC IDENTIFY
        // blinks the LED; no evdev device is looked for, no wait is logged
        input_path = "none";
        source = identify_source_find("pb2-identify");
        assert(put(l.path, "trigger", "[heartbeat]") == 0); // as sysfs shows it
        atomic_store(&stopping, false);
        atomic_store(&desired, true);
        pthread_t thread;
        assert(pthread_create(&thread, NULL, run, NULL) == 0);
        usleep(300000);
        assert(attribute(l.path, "trigger", value, sizeof value, false) == 0 && strcmp(value, "timer") == 0);
        atomic_store(&desired, false);
        usleep(300000);
        atomic_store(&stopping, true);
        assert(pthread_join(thread, NULL) == 0);
        assert(attribute(l.path, "trigger", value, sizeof value, false) == 0 && strcmp(value, "heartbeat") == 0);
        assert(input_scans == 0 && waiting == 0 && "FAIL: -B none must not look for an evdev device");
        puts("PASS: -B none: IDENTIFY blinks LED3 and gives its trigger back; no evdev device looked for");
    }
    puts("PASS: LED3 resolution, timer 126/126 and exact original trigger/settings restoration");
    return 0;
}
