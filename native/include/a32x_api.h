/* Shared between A32XSystems (provider) and A32XDisplays (consumer). Sim thread only. */
#pragma once
#include <stdint.h>

#define A32X_SYSTEMS_SIGNATURE "sava227.a32x.systems"
#define A32X_DISPLAYS_SIGNATURE "sava227.a32x.displays"
/* XPLMSendMessageToPlugin(systems, A32X_MSG_GET_API, &struct A32xApi): systems fills it when
 * version matches and sets `ready` to 1. */
#define A32X_MSG_GET_API 0x0A320001
#define A32X_API_VERSION 1u

typedef void (*A32xEventSink)(const char* name, const char* payload, void* ref);

typedef struct A32xApi {
    uint32_t version; /* in: A32X_API_VERSION */
    uint32_t ready;   /* out */
    /* name with prefix: "L:A32NX_X", "A:AIRSPEED INDICATED", "A:LIGHT LANDING:2", "E:ZULU TIME" */
    double (*get_var)(const char* name, const char* unit);
    void (*set_var)(const char* name, const char* unit, double value);
    int (*get_string)(const char* name, char* out, int cap); /* "A:ATC ID" etc.; returns length */
    void (*key_event)(const char* name, double v0, double v1); /* "A32NX.FCU_AP_1_PUSH", "TOGGLE_..." */
    void (*commbus_call)(const char* event, const char* payload);
    void (*set_h_event_sink)(A32xEventSink sink, void* ref);   /* H: events raised by the cockpit/modules */
    void (*set_commbus_sink)(A32xEventSink sink, void* ref);   /* comm bus calls made by the modules */
} A32xApi;
