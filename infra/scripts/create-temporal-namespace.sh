#!/bin/sh
set -eu

if temporal operator namespace describe -n "$TEMPORAL_NAMESPACE" --address "$TEMPORAL_ADDRESS" >/dev/null 2>&1; then
    echo "Temporal namespace '$TEMPORAL_NAMESPACE' already exists."
else
    temporal operator namespace create -n "$TEMPORAL_NAMESPACE" --address "$TEMPORAL_ADDRESS" --retention 7d
fi
