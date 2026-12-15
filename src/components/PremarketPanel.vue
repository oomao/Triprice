<script setup>
// 盤前技術訊號: whole-market daily KD / RSI / bias hits from data/premarket.json
// (built by scripts/fetch_premarket.py after each close), ranked by volume.
import { ref, reactive, computed, onMounted, watch } from 'vue'
import { RouterLink, useRouter } from 'vue-router'
import { fetchData } from '../lib/data.js'
import { computeFreshness, PREMARKET_SCHEDULE } from '../lib/freshness.js'

const router = useRouter()
const data = ref(null)
const loading = ref(true)
const error = ref(null)

onMounted(async () => {
  try {
    data.value = await fetchData('premarket.json')
  } catch (e) {
    error.value = e.message
  } finally {
    loading.value = false
  }
})

// Labels read their thresholds from the JSON so the page never disagrees with the script.
const SIGNALS = computed(() => {
  const p = data.value?.params || {}
  return [
    { key: 'A', label: '權值百大 · KD 金叉', short: '權值', color: '#7F77DD',
      desc: `市值前 ${p.cap_top ?? 100} 大，日 K 上穿 D` },
    { key: 'B', label: `低檔金叉 · K<${p.kd_low ?? 30}`, short: '低檔', color: '#1D9E75',
      desc: `全市場，K<${p.kd_low ?? 30} 且上穿 D` },
    { key: 'C', label: '乖離率偏高', short: '乖離', color: '#D85A30',
      desc: `${p.bias_n ?? 20} 日乖離 ≥ +${p.bias_min ?? 10}%` },
    { key: 'D', label: `RSI ≤ ${p.rsi_mid ?? 40}`, short: `R${p.rsi_mid ?? 40}`, color: '#378ADD',
      desc: `RSI(${p.rsi_n ?? 15}) 偏弱區` },
    { key: 'E', label: `RSI ≤ ${p.rsi_low ?? 30}`, short: `R${p.rsi_low ?? 30}`, color: '#185FA5',
      desc: `RSI(${p.rsi_n ?? 15}) 超賣區` },
  ]
})
const sigByKey = (k) => SIGNALS.value.find((s) => s.key === k)

// ---- persisted UI state ----
const STORAGE_KEY = 'triprice.premarket.v1'
const saved = (() => {
  try { return JSON.parse(localStorage.getItem(STORAGE_KEY) || '{}') } catch { return {} }
})()
const active = reactive(new Set(saved.active || []))
const mode = ref(saved.mode === 'all' ? 'all' : 'any')
const sortKey = ref(saved.sortKey || 'vol')
const sortDir = ref(saved.sortDir || 'desc')
const search = ref('')
// Whole-market scans pick up stocks that traded a handful of lots — their KD/RSI
// mean little. Off by default (spec: rank by volume), one click to drop them.
const MIN_VOL_OPTIONS = [0, 100, 500, 1000, 5000]
const minVol = ref(MIN_VOL_OPTIONS.includes(saved.minVol) ? saved.minVol : 0)
const PAGE = 50
const shown = ref(PAGE)

function persist() {
  try {
    localStorage.setItem(STORAGE_KEY, JSON.stringify({
      active: [...active], mode: mode.value, sortKey: sortKey.value, sortDir: sortDir.value,
      minVol: minVol.value,
    }))
  } catch { /* private mode */ }
}
watch([mode, sortKey, sortDir, minVol], persist)
watch([() => active.size, mode, search, sortKey, sortDir, minVol], () => { shown.value = PAGE })

function toggle(k) {
  active.has(k) ? active.delete(k) : active.add(k)
  persist()
}
function clearFilters() {
  active.clear()
  search.value = ''
  persist()
}

const SORT_DEFAULT_DIR = { vol: 'desc', chg_pct: 'desc', k: 'asc', bias: 'desc', rsi: 'asc', value: 'desc' }
function setSort(k) {
  if (sortKey.value === k) sortDir.value = sortDir.value === 'asc' ? 'desc' : 'asc'
  else { sortKey.value = k; sortDir.value = SORT_DEFAULT_DIR[k] || 'desc' }
}

// ---- derived ----
const rows = computed(() => data.value?.rows || [])
const liquid = computed(() => rows.value.filter((r) => r.vol >= minVol.value))
const counts = computed(() => {
  const c = { A: 0, B: 0, C: 0, D: 0, E: 0 }
  for (const r of liquid.value) for (const h of r.hits) c[h] += 1
  return c
})

const filtered = computed(() => {
  const keys = [...active]
  const q = search.value.trim()
  let list = liquid.value.filter((r) => {
    if (keys.length) {
      const ok = mode.value === 'all'
        ? keys.every((k) => r.hits.includes(k))
        : keys.some((k) => r.hits.includes(k))
      if (!ok) return false
    }
    return !q || r.code.includes(q) || r.name.includes(q)
  })
  const k = sortKey.value
  const dir = sortDir.value === 'asc' ? 1 : -1
  return [...list].sort((a, b) => {
    const av = a[k], bv = b[k]
    if (av == null && bv == null) return 0
    if (av == null) return 1
    if (bv == null) return -1
    return (av - bv) * dir || b.vol - a.vol
  })
})
const visible = computed(() => filtered.value.slice(0, shown.value))
const maxVol = computed(() => Math.max(1, ...filtered.value.map((r) => r.vol)))

// RSI ≤ 30 implies ≤ 40 — show only the stricter tag to keep rows short.
function tagsOf(r) {
  return r.hits.split('').filter((h) => !(h === 'D' && r.hits.includes('E')))
}
// "Multi-signal" counts the two RSI tiers once.
function signalCount(r) {
  return tagsOf(r).length
}

const freshness = computed(() =>
  computeFreshness(data.value?.generated, { schedule: PREMARKET_SCHEDULE, staleNote: '資料可能過期' })
)

// ---- formatting ----
const WEEKDAY = '日一二三四五六'
function fmtDate(iso) {
  if (!iso) return '—'
  const [y, m, d] = iso.split('-').map(Number)
  return `${m}/${d}（${WEEKDAY[new Date(y, m - 1, d).getDay()]}）`
}
function fmtPrice(n) {
  if (n == null || isNaN(n)) return '—'
  const d = Math.abs(n) >= 1000 ? 0 : Math.abs(n) >= 100 ? 1 : 2
  return Number(n).toLocaleString('en-US', { minimumFractionDigits: d, maximumFractionDigits: d })
}
function signed(n, d = 2, suffix = '%') {
  if (n == null || isNaN(n)) return '—'
  return (n > 0 ? '+' : '') + Number(n).toFixed(d) + suffix
}
const fmtInt = (n) => (n == null ? '—' : Number(n).toLocaleString('en-US'))
const upDown = (n) => (n == null ? 'text-slate-400' : n > 0 ? 'text-red-600' : n < 0 ? 'text-emerald-700' : 'text-slate-500')
function rsiClass(v) {
  if (v == null) return 'text-slate-400'
  if (v <= (data.value?.params?.rsi_low ?? 30)) return 'text-emerald-700 font-semibold'
  if (v <= (data.value?.params?.rsi_mid ?? 40)) return 'font-semibold'
  return 'text-slate-500'
}
const biasClass = (v) => (v == null ? 'text-slate-400' : v >= (data.value?.params?.bias_min ?? 10) ? 'text-red-600 font-semibold' : 'text-slate-500')

const COLS = 'md:grid-cols-[2rem_minmax(8rem,1.3fr)_4.5rem_4.25rem_5.75rem_4.5rem_4rem_3.25rem_minmax(8.5rem,1.4fr)]'
</script>

<template>
  <div>
    <div v-if="loading">
      <div class="grid grid-cols-2 lg:grid-cols-5 gap-2 mb-4">
        <div v-for="n in 5" :key="n" class="skel h-20"></div>
      </div>
      <div class="space-y-1.5"><div v-for="n in 8" :key="n" class="skel h-11"></div></div>
    </div>

    <div v-else-if="error" class="bg-white border border-[#e7e7e1] px-4 py-8 text-center text-sm text-slate-500">
      盤前訊號資料還沒產生（{{ error }}）。<br />
      <span class="text-xs">每個交易日收盤後由排程自動更新。</span>
    </div>

    <template v-else-if="data">
      <!-- Context line -->
      <div class="flex flex-wrap items-center gap-x-4 gap-y-1 mb-3 px-3 py-2 bg-white border border-[#e7e7e1] text-xs text-slate-600">
        <span>資料基準 <strong class="text-[#0a0e16] tnum">{{ fmtDate(data.date) }} 收盤</strong></span>
        <span class="tnum">掃描上市櫃 {{ fmtInt(data.universe) }} 檔 · 近 {{ data.history_days }} 個交易日</span>
        <span class="tnum">命中 {{ fmtInt(rows.length) }} 檔</span>
        <span
          v-if="freshness"
          class="sm:ml-auto inline-block px-1.5 py-px rounded border text-[10px] font-medium"
          :class="freshness.cls"
        >{{ freshness.label }}</span>
      </div>

      <!-- Signal cards (click to filter) -->
      <div class="grid grid-cols-2 sm:grid-cols-3 lg:grid-cols-5 gap-2 mb-3">
        <button
          v-for="s in SIGNALS"
          :key="s.key"
          type="button"
          class="text-left px-3 py-2.5 border transition min-w-0"
          :class="active.has(s.key)
            ? 'bg-[#0a0e16]/5 border-[#0a0e16]'
            : 'bg-white border-[#e7e7e1] hover:border-[#0a0e16]'"
          :aria-pressed="active.has(s.key)"
          @click="toggle(s.key)"
        >
          <div class="flex items-center gap-1.5 text-xs text-slate-600 min-w-0">
            <span class="dot" :style="{ background: s.color }"></span>
            <span class="truncate">{{ s.label }}</span>
          </div>
          <div class="mt-0.5 text-2xl font-bold tnum leading-tight">
            {{ fmtInt(counts[s.key]) }}<span class="ml-1 text-xs font-normal text-slate-500">檔</span>
          </div>
          <div class="text-[11px] text-slate-500 truncate">{{ s.desc }}</div>
        </button>
      </div>

      <!-- Filter controls -->
      <div class="flex flex-wrap items-center gap-2 mb-2 text-xs">
        <span class="text-slate-600 tnum">
          <template v-if="active.size || search">篩出 {{ fmtInt(filtered.length) }} 檔</template>
          <template v-else>五個條件合併共 {{ fmtInt(filtered.length) }} 檔</template>
          · 依{{ { vol: '成交量', chg_pct: '漲跌', k: 'K 值', bias: '乖離', rsi: 'RSI', value: '成交值' }[sortKey] }}{{ sortDir === 'asc' ? '由小到大' : '由大到小' }}
        </span>
        <button v-if="active.size || search" type="button" class="text-slate-400 hover:text-red-500" @click="clearFilters">✕ 清除</button>
        <div class="flex flex-wrap items-center gap-2 w-full sm:w-auto sm:ml-auto">
          <span v-if="active.size > 1" class="inline-flex shrink-0 whitespace-nowrap border border-[#d8d8d2]">
            <button
              type="button"
              class="px-2 py-1 transition"
              :class="mode === 'any' ? 'bg-[#0a0e16] text-white' : 'bg-white text-slate-600 hover:text-[#0a0e16]'"
              @click="mode = 'any'"
            >符合任一</button>
            <button
              type="button"
              class="px-2 py-1 border-l border-[#d8d8d2] transition"
              :class="mode === 'all' ? 'bg-[#0a0e16] text-white' : 'bg-white text-slate-600 hover:text-[#0a0e16]'"
              @click="mode = 'all'"
            >全部符合</button>
          </span>
          <label class="inline-flex shrink-0 items-center gap-1 whitespace-nowrap text-slate-500">
            成交量 ≥
            <select v-model.number="minVol" class="px-1.5 py-1 border border-[#d8d8d2] bg-white rounded text-xs">
              <option v-for="v in MIN_VOL_OPTIONS" :key="v" :value="v">{{ v ? `${fmtInt(v)} 張` : '不限' }}</option>
            </select>
          </label>
          <input
            v-model="search"
            type="search"
            placeholder="代號或名稱…"
            class="flex-1 min-w-[7rem] sm:flex-none sm:w-40 px-2.5 py-1 rounded border border-[#d8d8d2] bg-white text-xs focus:outline-none focus:border-[#0a0e16]"
          />
        </div>
      </div>

      <div class="bg-white border border-[#e7e7e1]">
        <!-- Column headers (desktop) -->
        <div class="hidden md:grid items-end gap-x-3 px-3 py-2 border-b border-[#e7e7e1] text-[11px] text-slate-500 select-none" :class="COLS">
          <span class="text-right">#</span>
          <span>股票</span>
          <span class="text-right">收盤</span>
          <button type="button" class="th text-right" @click="setSort('chg_pct')">漲跌<i v-if="sortKey === 'chg_pct'">{{ sortDir === 'asc' ? '▲' : '▼' }}</i></button>
          <button type="button" class="th text-right" @click="setSort('vol')">成交量（張）<i v-if="sortKey === 'vol'">{{ sortDir === 'asc' ? '▲' : '▼' }}</i></button>
          <button type="button" class="th text-right" title="日 KD(9)，粗體 = 當日 K 上穿 D" @click="setSort('k')">K / D<i v-if="sortKey === 'k'">{{ sortDir === 'asc' ? '▲' : '▼' }}</i></button>
          <button type="button" class="th text-right" :title="`收盤相對 ${data.params.bias_n} 日均線`" @click="setSort('bias')">乖離<i v-if="sortKey === 'bias'">{{ sortDir === 'asc' ? '▲' : '▼' }}</i></button>
          <button type="button" class="th text-right" :title="`RSI(${data.params.rsi_n})`" @click="setSort('rsi')">RSI<i v-if="sortKey === 'rsi'">{{ sortDir === 'asc' ? '▲' : '▼' }}</i></button>
          <span>命中訊號</span>
        </div>

        <!-- Mobile sort control -->
        <div class="md:hidden flex items-center gap-2 px-3 py-2 border-b border-[#e7e7e1] text-xs text-slate-500">
          排序
          <select :value="sortKey" class="px-2 py-1 border border-[#d8d8d2] bg-white rounded text-xs" @change="setSort($event.target.value)">
            <option value="vol">成交量</option>
            <option value="value">成交值</option>
            <option value="chg_pct">漲跌</option>
            <option value="k">K 值</option>
            <option value="bias">乖離</option>
            <option value="rsi">RSI</option>
          </select>
          <button type="button" class="px-2 py-1 border border-[#d8d8d2] rounded" @click="sortDir = sortDir === 'asc' ? 'desc' : 'asc'">
            {{ sortDir === 'asc' ? '小→大' : '大→小' }}
          </button>
        </div>

        <div
          v-for="(r, i) in visible"
          :key="r.code"
          class="grid grid-cols-[1fr_auto] items-center gap-x-3 gap-y-1.5 px-3 py-2.5 border-b border-slate-100 last:border-b-0 cursor-pointer hover:bg-slate-50 transition"
          :class="[COLS, signalCount(r) >= 3 ? 'multi' : '']"
          @click="router.push(`/stock/${r.code}`)"
        >
          <span class="hidden md:block text-right text-xs text-slate-400 tnum">{{ i + 1 }}</span>

          <!-- name -->
          <div class="min-w-0">
            <RouterLink :to="`/stock/${r.code}`" class="flex items-baseline gap-1.5 min-w-0" @click.stop>
              <span class="font-mono text-[11px] text-slate-500 shrink-0">{{ r.code }}</span>
              <span class="font-medium truncate">{{ r.name }}</span>
              <span v-if="r.mkt === '上櫃'" class="shrink-0 text-[10px] text-slate-400">櫃</span>
            </RouterLink>
            <div v-if="r.cap_rank != null && r.cap_rank <= data.params.cap_top" class="mt-0.5 text-[10px] text-slate-400 leading-none tnum">
              市值第 {{ r.cap_rank }} 名
            </div>
          </div>

          <!-- mobile: price + change -->
          <div class="md:hidden text-right tnum">
            <div class="font-semibold">{{ fmtPrice(r.close) }}</div>
            <div class="text-[11px] font-mono" :class="upDown(r.chg_pct)">{{ signed(r.chg_pct) }}</div>
          </div>

          <!-- desktop: price, change -->
          <div class="hidden md:block text-right tnum font-semibold">{{ fmtPrice(r.close) }}</div>
          <div class="hidden md:block text-right text-[13px] font-mono" :class="upDown(r.chg_pct)">{{ signed(r.chg_pct) }}</div>

          <!-- volume (desktop) -->
          <div class="hidden md:block text-right tnum text-[13px]" :title="`成交值 ${fmtInt(r.value)} 百萬`">
            {{ fmtInt(r.vol) }}
            <span class="block h-[3px] mt-1 ml-auto volbar" :style="{ width: `${Math.max(2, Math.round((r.vol / maxVol) * 100))}%` }"></span>
          </div>
          <div class="hidden md:block text-right tnum text-[13px]" :class="r.cross ? 'font-semibold' : 'text-slate-600'">
            {{ r.k.toFixed(0) }} / {{ r.d.toFixed(0) }}
          </div>
          <div class="hidden md:block text-right tnum text-[13px]" :class="biasClass(r.bias)">{{ signed(r.bias, 1) }}</div>
          <div class="hidden md:block text-right tnum text-[13px]" :class="rsiClass(r.rsi)">{{ r.rsi?.toFixed(0) ?? '—' }}</div>

          <!-- mobile second line: volume + indicators -->
          <div class="md:hidden col-span-2 flex flex-wrap items-center gap-x-3 gap-y-1 text-[11px] text-slate-500 tnum">
            <span>量 <span class="text-[#0a0e16]">{{ fmtInt(r.vol) }}</span> 張</span>
            <span :class="r.cross ? 'font-semibold text-[#0a0e16]' : ''">KD {{ r.k.toFixed(0) }}/{{ r.d.toFixed(0) }}</span>
            <span>乖離 <span :class="biasClass(r.bias)">{{ signed(r.bias, 1) }}</span></span>
            <span>RSI <span :class="rsiClass(r.rsi)">{{ r.rsi?.toFixed(0) ?? '—' }}</span></span>
          </div>

          <!-- tags -->
          <div class="col-span-2 md:col-span-1 flex flex-wrap gap-1">
            <span
              v-for="h in tagsOf(r)"
              :key="h"
              class="tag"
              :title="sigByKey(h).label"
            ><span class="dot" :style="{ background: sigByKey(h).color }"></span>{{ sigByKey(h).short }}</span>
          </div>
        </div>

        <div v-if="!filtered.length" class="px-4 py-10 text-center text-sm text-slate-500">
          {{ active.size > 1 && mode === 'all' ? '今天沒有股票同時符合這些條件' : '沒有符合條件的股票' }}
        </div>
        <button
          v-if="filtered.length > shown"
          type="button"
          class="w-full px-3 py-2.5 text-xs text-[#b4530b] hover:bg-slate-50 border-t border-[#e7e7e1]"
          @click="shown += PAGE"
        >顯示更多（還有 {{ filtered.length - shown }} 檔）</button>
      </div>

      <p class="mt-2 text-[11px] text-slate-500 leading-relaxed">
        日線、未還原權息（與多數看盤軟體預設相同）。KD({{ data.params.kd_n }}) 粗體 = 當日 K 由下往上穿過 D；
        RSI({{ data.params.rsi_n }}) 採 Wilder 平滑；乖離 = 收盤相對 {{ data.params.bias_n }} 日均線。
        只含普通股（不含 ETF、權證、特別股），上市 + 上櫃；灰底列 = 同時命中 3 個以上訊號。
        技術訊號只是篩選起點，不構成投資建議。
      </p>
    </template>
  </div>
</template>

<style scoped>
.th { display: inline-flex; align-items: baseline; gap: 2px; white-space: nowrap; }
.th:hover { color: var(--ink); }
.text-right.th { justify-content: flex-end; }
.th i { font-style: normal; font-size: 9px; color: var(--accent); }
.dot { display: inline-block; width: 7px; height: 7px; border-radius: 9999px; flex-shrink: 0; }
.tag {
  display: inline-flex; align-items: center; gap: 4px;
  padding: 1px 6px; font-size: 11px; line-height: 1.4; white-space: nowrap;
  border: 1px solid var(--rule); color: var(--ink-muted);
}
.volbar { background: var(--neutral); opacity: 0.45; }
.multi { background: var(--surface-2); }
</style>
