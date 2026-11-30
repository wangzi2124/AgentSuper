<script setup lang="ts">
import { computed, onMounted, onUnmounted, ref } from 'vue'
import MetricGauge from '../../components/MetricGauge.vue'
import { fetchStats } from '../../api/monitor'
import type { MonitorStats } from '../../types'

const stats = ref<MonitorStats | null>(null)
const loading = ref(true)
const error = ref('')
let timer: ReturnType<typeof setInterval> | undefined

async function load(initial = false) {
  try {
    stats.value = await fetchStats()
    if (initial) error.value = ''
  } catch (err: any) {
    if (initial) error.value = err.message
  } finally {
    if (initial) loading.value = false
  }
}

onMounted(() => {
  load(true)
  timer = setInterval(() => load(false), 5000)
})

onUnmounted(() => {
  if (timer !== undefined) clearInterval(timer)
})

const service = computed(() => stats.value?.service)

function fmtBytes(v?: number): string {
  const bytes = Number(v || 0)
  if (bytes >= 1024 ** 3) return `${(bytes / 1024 ** 3).toFixed(2)} GB`
  if (bytes >= 1024 ** 2) return `${(bytes / 1024 ** 2).toFixed(1)} MB`
  if (bytes >= 1024) return `${(bytes / 1024).toFixed(1)} KB`
  return `${bytes} B`
}

function uptime(v?: number): string {
  const seconds = Number(v || 0)
  if (seconds >= 86400) return `${Math.floor(seconds / 86400)}d ${Math.floor((seconds % 86400) / 3600)}h`
  if (seconds >= 3600) return `${Math.floor(seconds / 3600)}h ${Math.floor((seconds % 3600) / 60)}m`
  if (seconds >= 60) return `${Math.floor(seconds / 60)}m ${Math.floor(seconds % 60)}s`
  return `${Math.round(seconds)}s`
}
</script>

<template>
  <div class="m-monitor">
    <van-loading v-if="loading" class="loading" />
    <van-empty v-else-if="error" image="network" :description="error" />
    <template v-else-if="service">
      <div class="m-card m-card-pad">
        <div class="m-row">
          <span class="m-row-name">{{ service.name }}</span>
          <span class="m-pill">{{ service.available ? '采样正常' : '采样不可用' }}</span>
        </div>
        <div class="m-row">
          <span class="m-row-name">PID / 运行时间</span>
          <span class="m-row-val">{{ service.pid }} · {{ uptime(service.uptime_seconds) }}</span>
        </div>
      </div>

      <div class="m-sec-title">资源仪表盘</div>
      <div class="m-gauge-grid">
        <MetricGauge
          :value="service.cpu_percent"
          label="进程 CPU"
          caption="服务进程"
          accent="#31d2d2"
        />
        <MetricGauge
          :value="service.memory_percent"
          label="进程内存"
          caption="服务进程"
          accent="#4ade80"
        />
        <MetricGauge
          :value="service.host_cpu_percent"
          label="主机 CPU"
          caption="逻辑核平均"
          accent="#f0a742"
        />
        <MetricGauge
          :value="service.host_memory_percent"
          label="主机内存"
          caption="物理内存"
          accent="#f472b6"
        />
      </div>

      <div class="m-sec-title">内存明细</div>
      <div class="m-card m-card-pad">
        <div class="m-row">
          <span class="m-row-name">进程 RSS / VMS</span>
          <span class="m-row-val">{{ fmtBytes(service.memory_rss_bytes) }} / {{ fmtBytes(service.memory_vms_bytes) }}</span>
        </div>
        <div class="m-row">
          <span class="m-row-name">主机已用 / 总量</span>
          <span class="m-row-val">{{ fmtBytes(service.host_memory_used_bytes) }} / {{ fmtBytes(service.host_memory_total_bytes) }}</span>
        </div>
        <p v-if="!service.available" class="m-warning">资源采样不可用，请确认后端已安装 psutil。</p>
      </div>
    </template>
    <van-empty v-else description="服务资源指标不可用" />
  </div>
</template>

<style scoped>
.m-monitor { padding: 8px 12px 24px; }
.loading { display: flex; justify-content: center; padding: 48px 0; }
.m-sec-title {
  font-size: 13px;
  font-weight: 700;
  color: var(--text-secondary, #64748b);
  margin: 16px 2px 8px;
}
.m-card {
  background: var(--surface, #fff);
  border: 1px solid var(--border, #eef1f6);
  border-radius: var(--m-card-radius, 16px);
  box-shadow: var(--m-card-shadow, 0 2px 12px rgba(31, 41, 55, 0.06));
}
.m-card-pad { padding: 14px; }
.m-row { display: flex; align-items: center; justify-content: space-between; gap: 12px; min-height: 30px; }
.m-row-name { font-size: 13px; color: var(--text-secondary, #64748b); }
.m-row-val { font-size: 13px; font-weight: 600; color: var(--text, #0f172a); text-align: right; }
.m-pill {
  font-size: 11px;
  font-weight: 600;
  color: var(--primary, #2563eb);
  background: var(--primary-glow, rgba(37, 99, 235, 0.1));
  border-radius: 999px;
  padding: 4px 10px;
}
.m-gauge-grid { display: grid; grid-template-columns: repeat(2, minmax(0, 1fr)); gap: 10px; }
.m-warning { margin: 10px 0 0; font-size: 12px; color: var(--danger, #ef4444); }
</style>
