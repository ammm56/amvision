<template>
  <div v-if="pending || notice || available || selected" class="maintenance">
    <p v-if="pending" role="status">正在执行设备操作…</p>
    <p v-else-if="notice" :role="failed ? 'alert' : 'status'">{{ notice }}</p>
    <template v-if="!pending && target">
      <div v-if="!selected" class="buttons">
        <Button v-for="action in actions" :key="action.id" size="sm" @click="begin(action)">
          {{ action.label }}
        </Button>
      </div>
      <form v-else @submit.prevent="submit">
        <strong>{{ selected.label }} · {{ target.serial_number }}</strong>
        <p>{{ selected.hint }}</p>
        <p v-if="!available" role="status">当前操作暂不可用，已保留填写内容，等待设备状态更新。</p>
        <label>
          操作原因
          <input v-model="reason" required maxlength="256" autocomplete="off" placeholder="填写本次维护原因" />
        </label>
        <label class="confirmation">
          <input v-model="confirmed" type="checkbox" required />
          {{ selected.confirmation }}
        </label>
        <div class="buttons">
          <Button size="sm" @click="cancel">取消</Button>
          <Button type="submit" size="sm" variant="primary" :disabled="!available || !valid">
            确认{{ selected.label }}
          </Button>
        </div>
      </form>
    </template>
  </div>
</template>

<script lang="ts">
import { computed, reactive, ref, shallowRef, watch } from 'vue'

// 请求期间关闭再打开抽屉也不能重复提交。不同实例、Worker 和设备互不阻塞。
const inFlight = reactive(new Set<string>())
</script>

<script setup lang="ts">
import { getErrorMessage } from '@/shared/api/error'
import Button from '@/shared/ui/components/Button.vue'
import type { DeviceActionDefinition } from '../parameters/trusted-device-actions'
import { performRuntimeDeviceAction, type RuntimeDeviceTarget } from '../services/workflow-runtime.service'

const props = defineProps<{
  deviceKey: string
  runtimeId: string
  target: RuntimeDeviceTarget | null
  actions: DeviceActionDefinition[]
  expiresAt: number
}>()
const emit = defineEmits<{ refresh: []; completed: [token: string] }>()
const selected = shallowRef<DeviceActionDefinition | null>(null)
const reason = ref('')
const confirmed = ref(false)
const notice = ref('')
const failed = ref(false)
const pending = computed(() => inFlight.has(props.deviceKey))
const available = computed(() => !pending.value && props.target && props.actions.length > 0
  && (!selected.value || props.actions.includes(selected.value)))
const valid = computed(() => confirmed.value && reason.value.trim().length > 0 && reason.value.length <= 256)

function cancel() {
  selected.value = null
  reason.value = ''
  confirmed.value = false
}

function begin(action: DeviceActionDefinition) {
  notice.value = ''
  selected.value = action
}

// 同一令牌下短暂撤回操作只禁用提交。撤权、心跳过期或令牌变化必须重新确认。
watch([() => props.target?.state_token, () => props.target?.activation, pending], () => {
  if (!selected.value) return
  cancel()
  failed.value = true
  notice.value = '设备状态或操作权限已变化，请核对后重新操作。'
})

async function submit() {
  const { deviceKey, runtimeId, target } = props
  const action = selected.value
  if (!target || !action || !available.value || !valid.value || !props.actions.includes(action)) return
  if (Date.now() >= props.expiresAt) {
    cancel()
    failed.value = true
    notice.value = '心跳已过期，请刷新诊断后重新操作。'
    emit('refresh')
    return
  }
  const input = { ...target, action: action.id, reason: reason.value.trim(), confirmed: true as const }
  cancel()
  inFlight.add(deviceKey)
  try {
    const result = await performRuntimeDeviceAction(runtimeId, input)
    emit('completed', target.state_token)
    failed.value = result.format_id !== 'amvar.runtime-device-status.v1' || result.provider !== target.provider
      || result.serial_number !== target.serial_number || result.state !== action.resultState
    notice.value = failed.value
      ? `${action.label}未确认完成，请核对最新诊断。`
      : `${action.label}已完成。`
  } catch (error) {
    failed.value = true
    notice.value = `${action.label}失败，${getErrorMessage(error)}。请核对最新诊断。`
  } finally {
    inFlight.delete(deviceKey)
    emit('refresh')
  }
}
</script>

<style scoped>
.maintenance, form { display: grid; gap: 8px; }
.maintenance { margin-top: 8px; padding-top: 8px; border-top: 1px solid var(--am-border); }
.buttons, .confirmation { display: flex; align-items: center; flex-wrap: wrap; gap: 6px; }
.confirmation { flex-wrap: nowrap; }
form .buttons { justify-content: flex-end; }
input:not([type="checkbox"]) {
  display: block;
  width: 100%;
  box-sizing: border-box;
  margin-top: 4px;
  padding: 6px 8px;
  font: inherit;
  color: inherit;
  border: 1px solid var(--am-border);
  border-radius: 4px;
  background: transparent;
}
p { margin: 0; line-height: 1.5; }
[role="alert"] { color: #dc2626; }
</style>
