<script setup lang="ts">
import { computed } from 'vue'

interface OrderLike {
  orderId?: string
  status?: string
  amount?: number | string
  item?: string
  address?: string
  updatedAt?: string
}

/** 订单信息卡:单订单小卡 / orders 数组时表格形态(AI 调 queryOrder 后注入) */
const props = defineProps<{
  orderId?: string
  status?: string
  amount?: number | string
  item?: string
  address?: string
  updatedAt?: string
  orders?: OrderLike[]
}>()

const list = computed<OrderLike[]>(() => {
  if (Array.isArray(props.orders) && props.orders.length) return props.orders
  return [{ orderId: props.orderId, status: props.status, amount: props.amount, item: props.item, address: props.address, updatedAt: props.updatedAt }]
})

const hasAddress = computed(() => list.value.some((o) => o.address))

function statusTone(status?: string): string {
  if (!status) return ''
  if (/已完成|已签收|成功/.test(status)) return 'ok'
  if (/取消|失败|退/.test(status)) return 'bad'
  return 'going'
}
</script>

<template>
  <div class="orders">
    <div v-if="list.length === 1" class="single">
      <div class="s-row">
        <span class="oid">{{ list[0].orderId || '—' }}</span>
        <span class="status" :class="statusTone(list[0].status)">{{ list[0].status || '—' }}</span>
      </div>
      <div v-if="list[0].item" class="s-item">{{ list[0].item }}</div>
      <div class="s-row sub">
        <span v-if="list[0].amount != null" class="amount">¥{{ list[0].amount }}</span>
        <span v-if="list[0].updatedAt" class="ts">{{ list[0].updatedAt }}</span>
      </div>
      <div v-if="list[0].address" class="s-addr">📍 {{ list[0].address }}</div>
    </div>
    <table v-else class="tbl">
      <thead>
        <tr>
          <th>订单号</th>
          <th>状态</th>
          <th v-if="list.some((o) => o.item)">商品</th>
          <th>金额</th>
          <th v-if="hasAddress">地址</th>
        </tr>
      </thead>
      <tbody>
        <tr v-for="(o, i) in list" :key="o.orderId ?? i">
          <td class="oid">{{ o.orderId || '—' }}</td>
          <td><span class="status" :class="statusTone(o.status)">{{ o.status || '—' }}</span></td>
          <td v-if="list.some((x) => x.item)">{{ o.item || '—' }}</td>
          <td class="amount">{{ o.amount != null ? `¥${o.amount}` : '—' }}</td>
          <td v-if="hasAddress">{{ o.address || '—' }}</td>
        </tr>
      </tbody>
    </table>
  </div>
</template>

<style scoped>
.orders {
  font-size: 13px;
}
.s-row {
  display: flex;
  align-items: center;
  justify-content: space-between;
  gap: 10px;
}
.s-row.sub {
  margin-top: 4px;
}
.oid {
  font-family: var(--font-mono);
  font-size: 12px;
}
.status {
  padding: 1px 8px;
  border-radius: 10px;
  font-size: 11.5px;
  background: var(--surface-2);
  color: var(--muted);
  white-space: nowrap;
}
.status.ok {
  background: var(--primary-weak);
  color: var(--primary);
}
.status.bad {
  background: rgba(239, 68, 68, 0.12);
  color: var(--danger);
}
.status.going {
  background: rgba(177, 140, 255, 0.12);
  color: #b18cff;
}
.s-item {
  margin-top: 4px;
  color: var(--muted);
}
.amount {
  font-family: var(--font-mono);
  font-weight: 700;
  color: var(--primary);
}
.ts {
  color: var(--muted);
  font-size: 12px;
}
.s-addr {
  margin-top: 6px;
  color: var(--muted);
  font-size: 12px;
}
.tbl {
  border-collapse: collapse;
  width: 100%;
}
.tbl th,
.tbl td {
  border: 1px solid var(--border);
  padding: 6px 10px;
  text-align: left;
}
.tbl th {
  background: var(--surface-2);
  font-size: 12px;
  color: var(--muted);
}
.tbl .amount {
  color: var(--primary);
}
</style>
