<script setup lang="ts">
import { computed } from 'vue'
import {
  CloudSun, CloudRain, CloudSnow, CloudLightning, CloudFog, Cloud, Sun, Wind,
} from 'lucide-vue-next'

/** 天气信息卡(inline):props 由 AI 调 queryWeather 后经 renderUi 注入 */
const props = defineProps<{
  city?: string
  weather?: string
  tempLow?: number | string
  tempHigh?: number | string
  humidity?: number | string
  wind?: string
  windLevel?: number | string
}>()

const icon = computed(() => {
  const w = props.weather ?? ''
  if (/雷|闪电/.test(w)) return CloudLightning
  if (/雪/.test(w)) return CloudSnow
  if (/雨/.test(w)) return CloudRain
  if (/雾|霾/.test(w)) return CloudFog
  if (/阴/.test(w)) return Cloud
  if (/晴/.test(w)) return Sun
  return CloudSun
})

const tempRange = computed(() => {
  const lo = props.tempLow
  const hi = props.tempHigh
  if (lo == null && hi == null) return ''
  if (lo == null) return `${hi}°C`
  if (hi == null) return `${lo}°C`
  return `${lo}°C ~ ${hi}°C`
})
</script>

<template>
  <div class="weather">
    <div class="w-main">
      <component :is="icon" :size="34" class="w-icon" />
      <div class="w-city">
        <div class="city">{{ city || '未知城市' }}</div>
        <div class="cond">{{ weather || '—' }}</div>
      </div>
      <div class="w-temp">{{ tempRange || '—' }}</div>
    </div>
    <div class="w-meta">
      <span v-if="humidity != null" class="meta-item"><Wind :size="13" /> 湿度 {{ humidity }}%</span>
      <span v-if="wind || windLevel != null" class="meta-item">
        <Wind :size="13" /> {{ wind || '风' }}<template v-if="windLevel != null"> {{ windLevel }} 级</template>
      </span>
    </div>
  </div>
</template>

<style scoped>
.weather {
  display: flex;
  flex-direction: column;
  gap: 8px;
}
.w-main {
  display: flex;
  align-items: center;
  gap: 12px;
}
.w-icon {
  color: var(--primary);
  flex: 0 0 auto;
}
.w-city {
  min-width: 0;
}
.city {
  font-weight: 700;
  font-size: 15px;
}
.cond {
  color: var(--muted);
  font-size: 12.5px;
}
.w-temp {
  margin-left: auto;
  font-size: 20px;
  font-weight: 700;
  font-family: var(--font-mono);
}
.w-meta {
  display: flex;
  flex-wrap: wrap;
  gap: 14px;
  color: var(--muted);
  font-size: 12px;
}
.meta-item {
  display: inline-flex;
  align-items: center;
  gap: 4px;
}
</style>
