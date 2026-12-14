import { describe, expect, it } from 'vitest'

import type { V2Event } from '../../src/contracts/v2'
import {
  applyV2Event,
  applyV2Events,
  emptyRuntime,
  isTimelineMessageVisible,
} from '../../src/v2/runtime'

function deltaEvent(index: number): V2Event {
  return {
    id: `perf-${index}`,
    created: index,
    type: 'session.text.delta',
    data: {
      session_id: 'perf',
      assistant_message_id: 'active',
      ordinal: 0,
      delta: 'x',
    },
  } as unknown as V2Event
}

function runtimeWithHistory(size: number) {
  const runtime = emptyRuntime('perf')
  runtime.messages = Array.from({ length: size }, (_, index) => ({
    type: 'user' as const,
    id: `history-${index}`,
    time_created: index,
    text: 'history',
  }))
  runtime.messages.push({
    type: 'assistant',
    id: 'active',
    time_created: size,
    content: [{ type: 'text', text: '', ordinal: 0 }],
  })
  return runtime
}

function percentile95(samples: number[]): number {
  const ordered = samples.slice().sort((a, b) => a - b)
  return ordered[Math.ceil(ordered.length * 0.95) - 1] ?? 0
}

describe('v2 runtime large-history performance', () => {
  it('records reducer p95 for repeated text deltas at increasing history sizes', () => {
    const deltaCount = 250
    const events = Array.from({ length: deltaCount }, (_, index) => deltaEvent(index))
    for (const historySize of [500, 5000, 10000]) {
      let directRuntime = runtimeWithHistory(historySize)
      const directSamples: number[] = []
      const directFilterSamples: number[] = []
      for (const event of events) {
        const start = performance.now()
        directRuntime = applyV2Event(directRuntime, event)
        directSamples.push(performance.now() - start)
        const filterStart = performance.now()
        directRuntime.messages.filter(message => isTimelineMessageVisible(message, 'active'))
        directFilterSamples.push(performance.now() - filterStart)
      }

      let batchedRuntime = runtimeWithHistory(historySize)
      const batchedSamples: number[] = []
      const batchedFilterSamples: number[] = []
      const batchSize = 10
      for (let index = 0; index < events.length; index += batchSize) {
        const batch = events.slice(index, index + batchSize)
        const start = performance.now()
        batchedRuntime = applyV2Events(batchedRuntime, batch)
        batchedSamples.push((performance.now() - start) / batch.length)
        const filterStart = performance.now()
        batchedRuntime.messages.filter(message => isTimelineMessageVisible(message, 'active'))
        batchedFilterSamples.push((performance.now() - filterStart) / batch.length)
      }

      const directAssistant = directRuntime.messages[directRuntime.messages.length - 1]
      const batchedAssistant = batchedRuntime.messages[batchedRuntime.messages.length - 1]
      expect(directAssistant?.type).toBe('assistant')
      expect(batchedAssistant).toEqual(directAssistant)
      if (batchedAssistant?.type === 'assistant') {
        const text = batchedAssistant.content.find(part => part.type === 'text')
        expect(text?.text).toHaveLength(deltaCount)
      }
      console.info(
        `PERF V2 history=${historySize} deltas=${deltaCount} direct_reducer_p95_ms=${percentile95(directSamples).toFixed(4)} batched_reducer_per_delta_p95_ms=${percentile95(batchedSamples).toFixed(4)} direct_filter_p95_ms=${percentile95(directFilterSamples).toFixed(4)} batched_filter_per_delta_p95_ms=${percentile95(batchedFilterSamples).toFixed(4)}`,
      )
    }
  })
})
