<script setup lang="ts">
import { computed } from 'vue'

interface Item {
  product?: string
  stock?: number | string
  warehouse?: string
}

/** 库存表格卡(panel):单对象或 items 数组,低库存红行 */
const props = defineProps<{
  product?: string
  stock?: number | string
  warehouse?: string
  items?: Item[]
  /** 低于此数量标红(默认 80) */
  warnLevel?: number
}>()

const list = computed<Item[]>(() => {
  if (Array.isArray(props.items) && props.items.length) return props.items
  return [{ product: props.product, stock: props.stock, warehouse: props.warehouse }]
})

const warn = computed(() => Number(props.warnLevel ?? 80))

function low(item: Item): boolean {
  const s = Number(item.stock)
  return !Number.isNaN(s) && s < warn.value
}
</script>

<template>
  <table class="inv">
    <thead>
      <tr><th>商品</th><th class="num">库存</th><th>仓库</th></tr>
    </thead>
    <tbody>
      <tr v-for="(it, i) in list" :key="i" :class="{ low: low(it) }">
        <td>{{ it.product || '—' }}</td>
        <td class="num stock">{{ it.stock ?? '—' }}</td>
        <td>{{ it.warehouse || '—' }}</td>
      </tr>
    </tbody>
  </table>
</template>

<style scoped>
.inv {
  border-collapse: collapse;
  width: 100%;
  font-size: 13px;
}
.inv th,
.inv td {
  border: 1px solid var(--border);
  padding: 7px 10px;
  text-align: left;
}
.inv th {
  background: var(--surface-2);
  font-size: 12px;
  color: var(--muted);
}
.num {
  font-family: var(--font-mono);
  text-align: right;
}
tr.low .stock {
  color: var(--danger);
  font-weight: 700;
}
tr.low td {
  background: rgba(239, 68, 68, 0.05);
}
</style>
