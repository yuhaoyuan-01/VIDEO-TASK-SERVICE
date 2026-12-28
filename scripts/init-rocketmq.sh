#!/usr/bin/env bash
set -euo pipefail

ROCKETMQ_HOME="${ROCKETMQ_HOME:-/home/rocketmq/rocketmq-5.3.2}"
NAMESRV_ADDR="${NAMESRV_ADDR:-namesrv:9876}"
BROKER_CONF="${ROCKETMQ_HOME}/conf/broker.conf"
CLUSTER_NAME="DefaultCluster"
TOPIC="video-task-request"
GROUP="GID_VIDEO_WORKER"
MARKER_FILE="/tmp/rocketmq-init-complete"

MQADMIN="${ROCKETMQ_HOME}/bin/mqadmin"
BROKER_PID=""

log() {
  echo "[rocketmq-init] $*"
}

cleanup() {
  trap - TERM INT
  if [[ -n "${BROKER_PID}" ]] && kill -0 "${BROKER_PID}" 2>/dev/null; then
    log "Stopping broker (pid ${BROKER_PID})"
    kill -TERM "${BROKER_PID}" 2>/dev/null || true
    wait "${BROKER_PID}" || true
  fi
}
trap 'cleanup; exit 0' TERM INT

rm -f "${MARKER_FILE}"

log "Starting broker with embedded proxy (local mode)"
bash "${ROCKETMQ_HOME}/bin/mqbroker" --enable-proxy -c "${BROKER_CONF}" &
BROKER_PID=$!

wait_for_cluster() {
  local attempt
  local cluster_log="/tmp/rocketmq-cluster-list.log"
  for ((attempt = 1; attempt <= 90; attempt++)); do
    if ! kill -0 "${BROKER_PID}" 2>/dev/null; then
      log "Broker exited before the cluster became ready"
      wait "${BROKER_PID}" || true
      exit 1
    fi
    if bash "${MQADMIN}" clusterList -n "${NAMESRV_ADDR}" >"${cluster_log}" 2>&1 \
        && grep -q "${CLUSTER_NAME}" "${cluster_log}"; then
      log "Broker registered in cluster ${CLUSTER_NAME}"
      return 0
    fi
    if (( attempt % 10 == 0 )); then
      log "Waiting for broker registration (${attempt}/90)"
    fi
    sleep 2
  done
  log "Broker did not register in time; last mqadmin output:"
  cat "${cluster_log}" >&2 || true
  return 1
}

if ! wait_for_cluster; then
  cleanup
  exit 1
fi

log "Creating topic ${TOPIC} and consumer group ${GROUP}"
if ! bash "${MQADMIN}" updateTopic -n "${NAMESRV_ADDR}" -c "${CLUSTER_NAME}" \
    -t "${TOPIC}" -r 1 -w 1 >/tmp/rocketmq-init-topic.log 2>&1; then
  cat /tmp/rocketmq-init-topic.log >&2
  log "Failed to create topic ${TOPIC}"
  cleanup
  exit 1
fi

if ! bash "${MQADMIN}" updateSubGroup -n "${NAMESRV_ADDR}" -c "${CLUSTER_NAME}" \
    -g "${GROUP}" >/tmp/rocketmq-init-group.log 2>&1; then
  cat /tmp/rocketmq-init-group.log >&2
  log "Failed to create consumer group ${GROUP}"
  cleanup
  exit 1
fi

touch "${MARKER_FILE}"
log "RocketMQ initialization complete: topic=${TOPIC}, group=${GROUP}, proxy gRPC=8081, HTTP=8080"

wait "${BROKER_PID}"
