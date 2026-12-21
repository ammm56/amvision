// 独立入口不依赖工作台源码。所有 DOM 和事件都属于本次挂载。
export const apiMajor = 1
const version = '__VERSION__'

function element(parent, tag, text, className = '') {
  const el = document.createElement(tag)
  el.className = className
  if (text !== undefined) el.textContent = text
  parent.append(el)
  return el
}

function field(parent, label, value) {
  const row = element(parent, 'label', undefined, 'field')
  element(row, 'span', label)
  const input = element(row, 'input')
  input.value = value
  return input
}

function measurement(parent) {
  const gauge = element(parent, 'section', undefined, 'gauge')
  element(gauge, 'span', '模拟读数')
  const output = element(gauge, 'output')
  const ruler = element(gauge, 'div', undefined, 'ruler')
  const marker = element(ruler, 'i')
  const labels = element(gauge, 'div', undefined, 'scale')
  for (const tick of [15, 17.5, 20, 22.5, 25]) element(labels, 'span', String(tick))
  return bias => {
    output.textContent = (20 + bias).toFixed(2) + ' mm'
    marker.style.left = Math.max(0, Math.min(100, 50 + bias * 10)) + '%'
  }
}

function biasInput(parent) {
  const input = field(parent, '补偿量 (mm)', '0')
  input.type = 'number'
  input.min = '-5'
  input.max = '5'
  input.step = '0.25'
  input.required = true
  return input
}

function station(root, { signal, host, projectId, capabilities }) {
  root.className = 'station'
  const card = element(root, 'section', undefined, 'card')
  const heading = element(card, 'header')
  element(heading, 'h3', '标准件校验')
  element(heading, 'small', '模拟 · 界面 ' + version)
  element(card, 'p', '标准长度 20 mm，调整补偿量即可查看读数。此处的试算不写入工作流。')
  const form = element(card, 'div', undefined, 'form')
  const input = biasInput(form)
  const reset = element(form, 'button', '归零')
  const display = measurement(card)
  const draft = host.readDraft('station.v1')
  if (typeof draft?.input === 'string') input.value = draft.input
  const draw = () => {
    display(input.validity.valid ? input.valueAsNumber : 0)
    host.setDirty(input.valueAsNumber !== 0)
    host.writeDraft('station.v1', input.valueAsNumber === 0 ? null : { input: input.value })
  }
  input.addEventListener('input', draw, { signal })
  reset.addEventListener('click', () => { input.value = '0'; draw() }, { signal })
  draw()
  const tools = element(root, 'section', undefined, 'card')
  element(tools, 'h3', '项目工具')
  element(tools, 'p', '当前项目 · ' + projectId)
  const open = element(tools, 'div', undefined, 'form')
  const app = field(open, '工作流应用 ID', '')
  const go = element(open, 'button', '打开编辑器')
  go.disabled = !capabilities.includes('workflows.editor.open')
  const notice = element(tools, 'div', '', 'notice')
  notice.setAttribute('role', 'status')
  go.addEventListener('click', async () => {
    if (!app.value.trim()) { app.focus(); return }
    go.disabled = true
    try {
      const result = await host.openPage('workflows.editor.open', { applicationId: app.value.trim() })
      if (!signal.aborted) notice.textContent = result.status === 'missing' ? '当前项目未找到该应用' : result.status
    } catch {
      if (!signal.aborted) notice.textContent = '无法打开工作流，请核对当前项目'
    } finally {
      if (!signal.aborted) go.disabled = false
    }
  }, { signal })
  const choose = element(tools, 'button', '选择检测部署', 'secondary')
  choose.disabled = !capabilities.includes('deployments.select')
  const slot = element(tools, 'div')
  choose.addEventListener('click', async () => {
    choose.disabled = true
    try {
      const panel = await host.mountPanel('deployments.select', slot, { taskType: 'detection' })
      const result = await panel.result
      if (!signal.aborted) notice.textContent = result.deploymentId || '已取消选择'
    } catch {
      if (!signal.aborted) notice.textContent = '无法打开部署选择'
    } finally {
      if (!signal.aborted) choose.disabled = false
    }
  }, { signal })
  return { update() {}, dispose() { root.replaceChildren() } }
}

function bias(root, { host, signal }) {
  root.className = 'editor'
  const form = element(root, 'form', undefined, 'form')
  const input = biasInput(form)
  const apply = element(form, 'button', '应用补偿')
  const notice = element(root, 'small', '量规 ' + version + ' · 步进 0.25 mm')
  notice.setAttribute('role', 'status')
  let current
  let busy = false
  input.addEventListener('input', () => {
    host.writeDraft('bias.v1', { input: input.value, base: current.parameters.bias_mm ?? 0 })
  }, { signal })
  form.addEventListener('submit', async event => {
    event.preventDefault()
    if (busy || !current || current.readonly || !input.validity.valid) return
    busy = true
    apply.disabled = true
    input.disabled = true
    try {
      const answer = await host.commit(current.expected, { set: { bias_mm: input.valueAsNumber } })
      if (['applied', 'unchanged'].includes(answer.status)) host.writeDraft('bias.v1', null)
      if (!signal.aborted) notice.textContent = ({
        applied: '已应用到草稿', unchanged: '补偿量未变化', conflict: '草稿已变化，请重新核对',
        invalid: '补偿量无效', readonly: '该参数只读',
      })[answer.status] || '未应用'
    } catch {
      if (!signal.aborted) notice.textContent = '无法确认本次修改'
    } finally {
      busy = false
      if (!signal.aborted) input.disabled = apply.disabled = current.readonly
    }
  }, { signal })
  return {
    update(next) {
      if (!current || current.parameters.bias_mm !== next.parameters.bias_mm) {
        const base = next.parameters.bias_mm ?? 0
        const draft = !current && host.readDraft('bias.v1')
        input.value = draft && draft.base === base && typeof draft.input === 'string' ? draft.input : String(base)
        if (current) host.writeDraft('bias.v1', null)
      }
      current = next
      input.disabled = busy || next.readonly
      apply.disabled = busy || next.readonly
    },
    dispose() { root.replaceChildren() },
  }
}

function reading(root) {
  const display = measurement(root)
  return {
    update({ payload }) {
      const result = payload.value ?? payload.data ?? payload
      if (!Number.isFinite(result.bias_mm)) throw new Error('结果中缺少有效的补偿量')
      display(result.bias_mm)
    },
    dispose() { root.replaceChildren() },
  }
}

export const views = { station, bias, reading }
