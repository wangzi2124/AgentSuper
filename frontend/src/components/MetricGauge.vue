<script setup lang="ts">
import { computed, onBeforeUnmount, onMounted, ref, watch } from 'vue'
import * as echarts from 'echarts/core'
import { GaugeChart } from 'echarts/charts'
import { SVGRenderer } from 'echarts/renderers'

echarts.use([GaugeChart, SVGRenderer])

const props = withDefaults(defineProps<{
  value: number
  label: string
  caption?: string
  accent?: string
}>(), {
  caption: '',
  accent: '#31d2d2',
})

const host = ref<HTMLDivElement | null>(null)
const ready = ref(false)
const formatted = computed(() => `${(Number(props.value) || 0).toFixed(1)}%`)
let chart: ReturnType<typeof echarts.init> | null = null
let observer: ResizeObserver | null = null

function render() {
  if (!chart) return
  const value = Math.max(0, Math.min(100, Number(props.value) || 0))
  chart.setOption({
    animationDuration: 600,
    animationDurationUpdate: 600,
    series: [
      {
        type: 'gauge',
        center: ['50%', '57%'],
        radius: '88%',
        startAngle: 215,
        endAngle: -35,
        min: 0,
        max: 100,
        splitNumber: 10,
        axisLine: {
          roundCap: true,
          lineStyle: {
            width: 13,
            color: [
              [0.25, '#1f6f5c'],
              [0.55, '#2aa5a5'],
              [0.8, '#d99a2b'],
              [1, '#e25656'],
            ],
          },
        },
        pointer: {
          icon: 'path://M2.9,0.7L2.9,0.7c1.4,0,2.6,1.2,2.6,2.6v115c0,1.4-1.2,2.6-2.6,2.6l0,0c-1.4,0-2.6-1.2-2.6-2.6V3.3C0.3,1.9,1.5,0.7,2.9,0.7z',
          length: '59%',
          width: 5,
          offsetCenter: [0, '3%'],
          itemStyle: {
            color: props.accent,
            shadowBlur: 12,
            shadowColor: props.accent,
          },
        },
        anchor: {
          show: true,
          size: 12,
          itemStyle: { color: '#0b1620', borderColor: props.accent, borderWidth: 2 },
        },
        axisTick: {
          distance: -18,
          length: 5,
          lineStyle: { color: '#718793', width: 1 },
        },
        splitLine: {
          distance: -20,
          length: 12,
          lineStyle: { color: '#b8cdd6', width: 2 },
        },
        axisLabel: {
          distance: -36,
          color: '#7f97a3',
          fontSize: 9,
          formatter: (v: number) => (v % 20 === 0 ? String(v) : ''),
        },
        title: { show: false },
        detail: {
          valueAnimation: true,
          offsetCenter: [0, '46%'],
          formatter: (v: number) => `${Number(v).toFixed(1)}%`,
          color: '#eaf8fb',
          fontSize: 22,
          fontFamily: 'JetBrains Mono, Consolas, monospace',
          fontWeight: 700,
        },
        data: [{ value }],
      },
    ],
  })
}

onMounted(async () => {
  await Promise.resolve()
  if (!host.value || (host.value.clientWidth === 0 && host.value.clientHeight === 0)) return
  chart = echarts.init(host.value, undefined, { renderer: 'svg' })
  render()
  ready.value = true
  if (typeof ResizeObserver !== 'undefined') {
    observer = new ResizeObserver(() => chart?.resize())
    observer.observe(host.value)
  }
})

onBeforeUnmount(() => {
  observer?.disconnect()
  observer = null
  chart?.dispose()
  chart = null
})

watch(() => [props.value, props.accent], render)
</script>

<template>
  <div class="gauge">
    <div ref="host" class="gauge-canvas"></div>
    <div class="gauge-caption">
      <span v-if="!ready" class="gauge-fallback">{{ formatted }}</span>
      <span class="gauge-label">{{ label }}</span>
      <span v-if="caption" class="gauge-sub">{{ caption }}</span>
    </div>
  </div>
</template>

<style scoped>
.gauge {
  position: relative;
  min-width: 0;
  border-radius: 18px;
  padding: 12px 8px 10px;
  background:
    radial-gradient(circle at 50% 38%, rgba(49, 210, 210, 0.13), transparent 58%),
    linear-gradient(160deg, #101b27 0%, #0b1420 100%);
  border: 1px solid rgba(148, 174, 190, 0.18);
  box-shadow: inset 0 1px 0 rgba(255, 255, 255, 0.04), 0 10px 26px rgba(5, 12, 20, 0.18);
}
.gauge::before {
  content: '';
  position: absolute;
  inset: 6px;
  border-radius: 14px;
  border: 1px dashed rgba(148, 174, 190, 0.1);
  pointer-events: none;
}
.gauge-canvas { width: 100%; height: 168px; }
.gauge-caption { display: flex; flex-direction: column; align-items: center; gap: 2px; margin-top: -2px; }
.gauge-fallback { font-size: 20px; font-weight: 700; color: #eaf8fb; font-variant-numeric: tabular-nums; }
.gauge-label { font-size: 13px; font-weight: 700; color: #d8eaf0; letter-spacing: 0.02em; }
.gauge-sub { font-size: 11px; color: #7f97a3; }
</style>
