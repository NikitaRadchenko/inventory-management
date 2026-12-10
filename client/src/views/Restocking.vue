<template>
  <div class="restocking">
    <div class="page-header">
      <h2>{{ t('restocking.title') }}</h2>
      <p>{{ t('restocking.description') }}</p>
    </div>

    <div v-if="loading" class="loading">{{ t('common.loading') }}</div>
    <div v-else-if="error" class="error">{{ error }}</div>
    <div v-else>
      <div class="card budget-card">
        <div class="budget-header">
          <label for="budget-slider" class="budget-label">{{ t('restocking.budgetLabel') }}</label>
          <div class="budget-value">{{ formatUsd(budget) }}</div>
        </div>
        <input
          id="budget-slider"
          class="budget-slider"
          type="range"
          min="0"
          :max="maxBudget"
          step="1000"
          :value="budget"
          @input="onBudgetInput"
        />
        <div class="budget-scale">
          <span>{{ formatUsd(0) }}</span>
          <span>{{ t('restocking.maxBudget') }}: {{ formatUsd(maxBudget) }}</span>
        </div>
      </div>

      <div class="stats-grid">
        <div class="stat-card info">
          <div class="stat-label">{{ t('restocking.orderTotal') }}</div>
          <div class="stat-value">{{ formatUsd(totalCents / 100) }}</div>
        </div>
        <div class="stat-card success">
          <div class="stat-label">{{ t('restocking.remainingBudget') }}</div>
          <div class="stat-value">{{ formatUsd(remainingCents / 100) }}</div>
        </div>
        <div class="stat-card warning">
          <div class="stat-label">{{ t('restocking.orderLeadTime') }}</div>
          <div class="stat-value">{{ orderLeadTime === null ? '-' : orderLeadTime }}</div>
        </div>
      </div>

      <div v-if="success" class="message success-message">
        {{ t('restocking.success', { orderNumber: success.order_number, days: success.lead_time_days }) }}
        <router-link to="/orders">{{ t('restocking.viewOrders') }}</router-link>
      </div>
      <div v-if="submitError" class="message error-message">
        {{ t('restocking.errorPrefix') }}: {{ submitError }}
      </div>

      <div class="card">
        <div class="card-header">
          <h3 class="card-title">{{ t('restocking.recommendedItems') }} ({{ candidates.length }})</h3>
          <button
            class="place-order-btn"
            type="button"
            :disabled="!canPlaceOrder"
            @click="placeOrder"
          >
            {{ submitting ? t('restocking.placing') : t('restocking.placeOrder') }}
          </button>
        </div>

        <div v-if="candidates.length === 0" class="loading">{{ t('restocking.empty') }}</div>
        <div v-else class="table-container">
          <table>
            <thead>
              <tr>
                <th>{{ t('restocking.table.item') }}</th>
                <th>{{ t('restocking.table.sku') }}</th>
                <th class="num">{{ t('restocking.table.shortage') }}</th>
                <th class="col-supplier">{{ t('restocking.table.supplier') }}</th>
                <th class="num">{{ t('restocking.table.unitCost') }}</th>
                <th class="num">{{ t('restocking.table.quantity') }}</th>
                <th class="num">{{ t('restocking.table.lineTotal') }}</th>
                <th class="num">{{ t('restocking.table.leadTime') }}</th>
              </tr>
            </thead>
            <tbody>
              <template v-for="row in candidates" :key="row.sku">
                <tr>
                  <td><strong>{{ translateProductName(row.name) }}</strong></td>
                  <td>{{ row.sku }}</td>
                  <td class="num">{{ row.shortage.toLocaleString() }}</td>
                  <td class="col-supplier">
                    <select
                      class="supplier-select"
                      :value="selectedOffer(row).supplier_id"
                      @change="onSupplierChange(row, $event.target.value)"
                    >
                      <option
                        v-for="offer in validOffers(row)"
                        :key="offer.supplier_id"
                        :value="offer.supplier_id"
                      >
                        {{ offer.supplier_name }} - {{ formatUsd(offer.unit_cost) }} - {{ offer.lead_time_days }}d{{ isRecommended(row, offer) ? ' (' + t('restocking.supplier.recommended') + ')' : '' }}
                      </option>
                    </select>
                    <div class="supplier-actions">
                      <template v-if="isManual(row)">
                        <span class="manual-tag">{{ t('restocking.supplier.manual') }}</span>
                        <button type="button" class="link-btn" @click="onSupplierChange(row, recommendedOffer(row).supplier_id)">
                          {{ t('restocking.supplier.useRecommended') }}
                        </button>
                      </template>
                      <!-- The closed select truncates its label, so state the recommendation explicitly -->
                      <span v-else class="recommended-tag">{{ t('restocking.supplier.recommended') }}</span>
                      <button type="button" class="link-btn" @click="toggleExpanded(row.sku)">
                        {{ expanded[row.sku] ? t('restocking.supplier.hideCompare') : t('restocking.supplier.compare') }}
                      </button>
                    </div>
                  </td>
                  <td class="num">{{ formatUsd(selectedOffer(row).unit_cost) }}</td>
                  <td class="num">
                    <input
                      class="qty-input"
                      type="number"
                      min="0"
                      step="1"
                      :value="quantities[row.sku]"
                      @input="onQuantityInput(row, $event)"
                    />
                    <div v-if="capNotes[row.sku]" class="cap-note">
                      {{ t(capNotes[row.sku].type === 'shortage' ? 'restocking.cappedByShortage' : 'restocking.cappedByBudget', { max: capNotes[row.sku].max }) }}
                    </div>
                  </td>
                  <td class="num">{{ formatUsd(lineCents(row) / 100) }}</td>
                  <td class="num">{{ selectedOffer(row).lead_time_days }}</td>
                </tr>
                <tr v-if="expanded[row.sku]" class="compare-row">
                  <td colspan="8">
                    <div class="compare-title">{{ t('restocking.supplier.comparisonTitle', { sku: row.sku }) }}</div>
                    <table class="compare-table">
                      <thead>
                        <tr>
                          <th>{{ t('restocking.supplier.table.supplier') }}</th>
                          <th>{{ t('restocking.supplier.table.country') }}</th>
                          <th class="num">{{ t('restocking.supplier.table.unitCost') }}</th>
                          <th class="num">{{ t('restocking.supplier.table.leadTime') }}</th>
                          <th class="num">{{ t('restocking.supplier.table.score') }}</th>
                          <th></th>
                        </tr>
                      </thead>
                      <tbody>
                        <tr
                          v-for="offer in validOffers(row)"
                          :key="offer.supplier_id"
                          :class="{ 'selected-offer': offer.supplier_id === selectedOffer(row).supplier_id }"
                        >
                          <td>
                            {{ offer.supplier_name }}
                            <span v-if="isRecommended(row, offer)" class="badge success">{{ t('restocking.supplier.recommended') }}</span>
                          </td>
                          <td>{{ offer.country }}</td>
                          <td class="num">{{ formatUsd(offer.unit_cost) }}</td>
                          <td class="num">{{ offer.lead_time_days }}</td>
                          <td class="num">{{ offer.score }}</td>
                          <td class="num">
                            <strong v-if="offer.supplier_id === selectedOffer(row).supplier_id">{{ t('restocking.supplier.selected') }}</strong>
                            <button v-else type="button" class="link-btn" @click="onSupplierChange(row, offer.supplier_id)">
                              {{ t('restocking.supplier.select') }}
                            </button>
                          </td>
                        </tr>
                      </tbody>
                    </table>
                    <div class="compare-help">{{ t('restocking.supplier.scoreHelp') }}</div>
                  </td>
                </tr>
              </template>
            </tbody>
          </table>
        </div>
      </div>
    </div>
  </div>
</template>

<script>
import { ref, reactive, computed, onMounted } from 'vue'
import { api } from '../api'
import { useI18n } from '../composables/useI18n'
import { formatCurrencyWithDecimals } from '../utils/currency'

const STEP = 1000

export default {
  name: 'Restocking',
  setup() {
    const { t, translateProductName } = useI18n()

    const loading = ref(true)
    const error = ref(null)
    const shortages = ref([])
    const budget = ref(0) // whole USD, multiple of STEP
    const quantities = reactive({}) // sku -> integer quantity
    const capNotes = reactive({}) // sku -> { type: 'shortage' | 'budget', max }
    const submitting = ref(false)
    const submitError = ref(null)
    const success = ref(null)

    // Restocking money is always USD; never use the JPY conversion
    const formatUsd = (amount) => formatCurrencyWithDecimals(amount, 'USD', 2)

    const selectedSuppliers = reactive({}) // sku -> chosen supplier_id
    const expanded = reactive({}) // sku -> comparison row open

    // Only offers with a usable price can be ordered
    const validOffers = (row) =>
      (row.offers || []).filter(o => Number.isFinite(o.unit_cost) && o.unit_cost > 0)

    // Offers arrive best-first from the server; the recommendation is never recomputed here
    const recommendedOffer = (row) => {
      const offers = validOffers(row)
      return offers.find(o => o.supplier_id === row.recommended_supplier_id) || offers[0]
    }
    const selectedOffer = (row) => {
      const offers = validOffers(row)
      return offers.find(o => o.supplier_id === selectedSuppliers[row.sku]) || recommendedOffer(row)
    }
    const isRecommended = (row, offer) => offer.supplier_id === recommendedOffer(row).supplier_id
    const isManual = (row) => selectedOffer(row).supplier_id !== recommendedOffer(row).supplier_id
    const toggleExpanded = (sku) => { expanded[sku] = !expanded[sku] }

    // Unit cost of the selected offer in integer cents; all math below uses cents to avoid float drift
    const costCents = (row) => Math.round(selectedOffer(row).unit_cost * 100)

    // Ranked candidates: shortage desc, tie-break by sku. Rows without a valid offer cannot be ordered.
    const candidates = computed(() => {
      return shortages.value
        .filter(r => r.shortage > 0 && validOffers(r).length > 0)
        .slice()
        .sort((a, b) => (b.shortage - a.shortage) || (a.sku < b.sku ? -1 : a.sku > b.sku ? 1 : 0))
    })

    // Max = cost of every candidate at full shortage using the RECOMMENDED offer price,
    // rounded up to next 1000 USD (min 1000). Independent of manual supplier choices.
    const maxBudget = computed(() => {
      const cents = candidates.value.reduce(
        (sum, r) => sum + Math.round(recommendedOffer(r).unit_cost * 100) * r.shortage, 0)
      return Math.max(STEP, Math.ceil(cents / 100 / STEP) * STEP)
    })

    const lineCents = (row) => costCents(row) * (quantities[row.sku] || 0)

    const totalCents = computed(() => candidates.value.reduce((sum, r) => sum + lineCents(r), 0))
    const budgetCents = computed(() => budget.value * 100)
    const remainingCents = computed(() => budgetCents.value - totalCents.value)

    const orderLeadTime = computed(() => {
      const days = candidates.value
        .filter(r => (quantities[r.sku] || 0) > 0)
        .map(r => selectedOffer(r).lead_time_days)
      return days.length ? Math.max(...days) : null
    })

    // Greedy fill in rank order using each row's CURRENTLY SELECTED supplier price:
    // full shortage if it fits the remaining budget, else the largest affordable partial
    // quantity, else 0. Discards manual quantity edits but keeps supplier choices.
    const recompute = () => {
      let remaining = budgetCents.value
      for (const key of Object.keys(capNotes)) delete capNotes[key]
      for (const row of candidates.value) {
        const unit = costCents(row)
        let qty = 0
        if (unit * row.shortage <= remaining) {
          qty = row.shortage
        } else {
          const partial = Math.floor(remaining / unit)
          if (partial > 0) qty = partial
        }
        quantities[row.sku] = qty
        remaining -= unit * qty
      }
    }

    // A different supplier means a different unit cost, so the existing quantity may no
    // longer fit the budget. Keep it if it still fits; otherwise reduce to the largest
    // affordable quantity (same behaviour as a manual quantity edit).
    const onSupplierChange = (row, supplierId) => {
      selectedSuppliers[row.sku] = supplierId
      delete capNotes[row.sku]
      const otherCents = totalCents.value - lineCents(row) // other rows are unaffected
      const room = budgetCents.value - otherCents
      const unit = costCents(row)
      const qty = quantities[row.sku] || 0
      if (qty * unit > room) {
        const cap = Math.max(0, Math.min(row.shortage, Math.floor(room / unit)))
        quantities[row.sku] = cap
        capNotes[row.sku] = { type: 'budget', max: cap }
      }
    }

    const onBudgetInput = (e) => {
      const v = Math.round(Number(e.target.value) / STEP) * STEP
      budget.value = Math.min(Math.max(v, 0), maxBudget.value)
      recompute()
    }

    // Clamp edit to an integer in [0, min(shortage, affordable)], where affordable is
    // computed from the budget minus every OTHER row so the total can never exceed budget.
    const onQuantityInput = (row, e) => {
      let q = Number(e.target.value)
      if (!Number.isFinite(q) || q < 0) q = 0
      q = Math.floor(q)

      const otherCents = totalCents.value - lineCents(row)
      const affordable = Math.max(0, Math.floor((budgetCents.value - otherCents) / costCents(row)))
      const cap = Math.min(row.shortage, affordable)

      delete capNotes[row.sku]
      if (q > cap) {
        capNotes[row.sku] = { type: row.shortage <= affordable ? 'shortage' : 'budget', max: cap }
        q = cap
      }
      quantities[row.sku] = q
      e.target.value = String(q) // keep the field in sync even if state value is unchanged
    }

    const loadShortages = async (initial = false) => {
      try {
        if (initial) loading.value = true
        error.value = null
        const data = await api.getRestockingShortages()
        // Preserve manual supplier choices across reloads (e.g. after placing an order) when
        // that supplier still offers the SKU; otherwise fall back to the recommendation.
        const previous = { ...selectedSuppliers }
        for (const key of Object.keys(selectedSuppliers)) delete selectedSuppliers[key]
        for (const row of data) {
          const chosen = previous[row.sku]
          if (chosen && (row.offers || []).some(o => o.supplier_id === chosen)) {
            selectedSuppliers[row.sku] = chosen
          }
        }
        shortages.value = data
        const max = maxBudget.value
        if (initial) {
          budget.value = Math.min(max, Math.round(max * 0.5 / STEP) * STEP)
        } else {
          budget.value = Math.min(budget.value, max)
        }
        recompute()
      } catch (err) {
        error.value = 'Failed to load shortages: ' + err.message
      } finally {
        if (initial) loading.value = false
      }
    }

    const canPlaceOrder = computed(() => {
      return !submitting.value &&
        candidates.value.some(r => (quantities[r.sku] || 0) > 0) &&
        totalCents.value <= budgetCents.value
    })

    const placeOrder = async () => {
      if (!canPlaceOrder.value) return
      submitting.value = true
      submitError.value = null
      success.value = null
      try {
        const items = candidates.value
          .filter(r => quantities[r.sku] > 0)
          .map(r => ({ sku: r.sku, quantity: quantities[r.sku], supplier_id: selectedOffer(r).supplier_id }))
        success.value = await api.createRestockingOrder({ budget: budget.value, items })
        // Reload so outstanding quantities drop and the same shortage isn't recommended twice
        await loadShortages()
      } catch (err) {
        const status = err.response && err.response.status
        const detail = err.response && err.response.data && err.response.data.detail
        // 422 detail is an array of validation errors: show a generic message
        submitError.value = typeof detail === 'string' ? detail : (status === 422 ? t('restocking.validationError') : err.message)
        if (status === 409) await loadShortages()
      } finally {
        submitting.value = false
      }
    }

    onMounted(() => loadShortages(true))

    return {
      t,
      translateProductName,
      loading,
      error,
      budget,
      maxBudget,
      candidates,
      quantities,
      capNotes,
      totalCents,
      remainingCents,
      orderLeadTime,
      submitting,
      submitError,
      success,
      canPlaceOrder,
      formatUsd,
      lineCents,
      expanded,
      validOffers,
      recommendedOffer,
      selectedOffer,
      isRecommended,
      isManual,
      toggleExpanded,
      onSupplierChange,
      onBudgetInput,
      onQuantityInput,
      placeOrder
    }
  }
}
</script>

<style scoped>
.budget-card {
  padding: 1.5rem;
  margin-bottom: 1.5rem;
}

.budget-header {
  display: flex;
  justify-content: space-between;
  align-items: baseline;
  margin-bottom: 1rem;
}

.budget-label {
  font-size: 0.875rem;
  font-weight: 500;
  color: #64748b;
}

.budget-value {
  font-size: 2rem;
  font-weight: 700;
  color: #0f172a;
}

.budget-scale {
  display: flex;
  justify-content: space-between;
  margin-top: 0.5rem;
  font-size: 0.813rem;
  color: #64748b;
}

/* Range slider: slate track, blue thumb (WebKit + Firefox) */
.budget-slider {
  -webkit-appearance: none;
  appearance: none;
  width: 100%;
  height: 8px;
  background: transparent;
  cursor: pointer;
}

.budget-slider::-webkit-slider-runnable-track {
  height: 8px;
  background: #e2e8f0;
  border-radius: 4px;
}

.budget-slider::-moz-range-track {
  height: 8px;
  background: #e2e8f0;
  border-radius: 4px;
}

.budget-slider::-webkit-slider-thumb {
  -webkit-appearance: none;
  appearance: none;
  width: 22px;
  height: 22px;
  margin-top: -7px;
  border-radius: 50%;
  background: #3b82f6;
  border: 2px solid white;
  box-shadow: 0 1px 3px rgba(15, 23, 42, 0.3);
}

.budget-slider::-moz-range-thumb {
  width: 18px;
  height: 18px;
  border-radius: 50%;
  background: #3b82f6;
  border: 2px solid white;
  box-shadow: 0 1px 3px rgba(15, 23, 42, 0.3);
}

.budget-slider:focus-visible {
  outline: 2px solid #93c5fd;
  outline-offset: 4px;
}

.num {
  text-align: right;
}

.qty-input {
  width: 90px;
  padding: 0.375rem 0.5rem;
  border: 1px solid #e2e8f0;
  border-radius: 6px;
  text-align: right;
  color: #0f172a;
  font-size: 0.875rem;
}

.qty-input:focus {
  outline: none;
  border-color: #3b82f6;
  box-shadow: 0 0 0 2px rgba(59, 130, 246, 0.2);
}

.cap-note {
  margin-top: 0.25rem;
  font-size: 0.75rem;
  color: #ef4444;
}

.place-order-btn {
  padding: 0.5rem 1.25rem;
  background: #3b82f6;
  color: white;
  border: none;
  border-radius: 6px;
  font-weight: 500;
  cursor: pointer;
}

.place-order-btn:hover:not(:disabled) {
  background: #2563eb;
}

.place-order-btn:disabled {
  background: #94a3b8;
  cursor: not-allowed;
}

.message {
  padding: 0.75rem 1rem;
  border-radius: 8px;
  margin-bottom: 1.5rem;
  font-size: 0.875rem;
}

.success-message {
  background: #ecfdf5;
  border: 1px solid #10b981;
  color: #065f46;
}

.success-message a {
  margin-left: 0.5rem;
  color: #3b82f6;
  font-weight: 500;
}

.error-message {
  background: #fef2f2;
  border: 1px solid #ef4444;
  color: #991b1b;
}
.col-supplier {
  min-width: 260px;
  width: 260px;
}

.supplier-select {
  width: 250px;
  padding: 0.375rem 0.5rem;
  border: 1px solid #e2e8f0;
  border-radius: 6px;
  background: white;
  color: #0f172a;
  font-size: 0.813rem;
}

.supplier-select:focus {
  outline: none;
  border-color: #3b82f6;
  box-shadow: 0 0 0 2px rgba(59, 130, 246, 0.2);
}

.supplier-actions {
  display: flex;
  align-items: center;
  gap: 0.5rem;
  margin-top: 0.25rem;
  font-size: 0.75rem;
}

.manual-tag {
  padding: 0.0625rem 0.375rem;
  border-radius: 4px;
  background: #f1f5f9;
  color: #475569;
  font-weight: 500;
}

.recommended-tag {
  padding: 0.0625rem 0.375rem;
  border-radius: 4px;
  background: #dcfce7;
  color: #166534;
  font-weight: 500;
}

.link-btn {
  padding: 0;
  background: none;
  border: none;
  color: #3b82f6;
  font-size: 0.75rem;
  cursor: pointer;
}

.link-btn:hover {
  color: #2563eb;
  text-decoration: underline;
}

.compare-row > td {
  background: #f8fafc;
  padding: 0.75rem 1rem;
}

.compare-title {
  font-size: 0.813rem;
  font-weight: 600;
  color: #0f172a;
  margin-bottom: 0.5rem;
}

.compare-table {
  width: 100%;
  font-size: 0.813rem;
  background: white;
}

.compare-table .selected-offer td {
  background: #eff6ff;
}

.compare-help {
  margin-top: 0.5rem;
  font-size: 0.75rem;
  color: #64748b;
}
</style>
