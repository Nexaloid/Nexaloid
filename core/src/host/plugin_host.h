#ifndef NEXALOID_PLUGIN_HOST_H
#define NEXALOID_PLUGIN_HOST_H
#include "nexaloid_plugin.h"
#include "runtime.h"

/* Caller holds the write lock for the entire domain or plugin load. */
NxStatus nx_plugin_load_locked(NxEngine *engine, const char *path, const char *json);

#endif
