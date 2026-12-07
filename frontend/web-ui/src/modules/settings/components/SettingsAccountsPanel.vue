<template>
  <section class="settings-panel settings-accounts-panel">
    <header class="settings-panel__heading">
      <div>
        <h2>{{ t('settingsDiagnostics.sections.accounts') }}</h2>
      </div>
      <div class="settings-panel__actions">
        <Button variant="secondary" :disabled="mutationBusy" :loading="usersLoading" @click="loadUsers">
          <RefreshCw :size="16" />
          {{ t('common.refresh') }}
        </Button>
        <Button variant="primary" :disabled="!canMutate" @click="openCreateUser">
          <UserPlus :size="16" />
          {{ t('settingsDiagnostics.actions.createUser') }}
        </Button>
      </div>
    </header>

    <InlineError :message="errorMessage" />
    <InlineMessage v-if="statusMessage" tone="success" :message="statusMessage" />
    <InlineMessage v-if="!canWrite" tone="info" :message="t('settingsDiagnostics.plan.readonly')" />
    <div v-if="unconfirmed" class="settings-result-warning">
      <InlineMessage tone="warning" :message="t(unconfirmed.secret ? 'settingsDiagnostics.plan.unknownSecret' : 'settingsDiagnostics.plan.unknownResult')" />
      <Button v-if="unconfirmed.verified" size="sm" :disabled="mutationBusy || usersLoading" @click="unconfirmed = null">{{ t('common.close') }}</Button>
    </div>

    <div class="settings-account-workspace">
      <aside v-if="users.length" class="settings-user-directory" :aria-label="t('userAccess.userDirectory')">
        <div class="settings-user-directory__heading">
          <span>{{ t('userAccess.userDirectory') }}</span>
          <span>{{ users.length }}</span>
        </div>
        <div class="settings-user-directory__list">
        <button
          v-for="user in users"
          :key="user.user_id"
          type="button"
          class="settings-user-item"
          :class="{ 'is-selected': user.user_id === selectedUserId }"
          :aria-pressed="user.user_id === selectedUserId"
          :disabled="mutationBusy"
          @click="selectUser(user.user_id)"
        >
          <span class="settings-user-item__identity">
            <strong :title="user.display_name || user.username">{{ user.display_name || user.username }}</strong>
            <small v-if="user.display_name && user.display_name !== user.username" :title="user.username">{{ user.username }}</small>
          </span>
          <StatusBadge :status="user.is_active ? 'enabled' : 'disabled'" :label="user.is_active ? t('settingsDiagnostics.status.enabled') : t('settingsDiagnostics.status.disabled')" />
        </button>
        </div>
      </aside>

      <section v-if="selectedUser" class="settings-account-detail">
        <section class="settings-account-card">
          <header class="settings-account-detail__header">
            <div class="settings-account-identity">
              <span class="settings-session-identity__icon"><UserRound :size="19" aria-hidden="true" /></span>
              <div>
                <div class="settings-account-identity__name">
                  <h3>{{ selectedUser.display_name || selectedUser.username }}</h3>
                  <StatusBadge :status="selectedUser.is_active ? 'enabled' : 'disabled'" :label="selectedUser.is_active ? t('settingsDiagnostics.status.enabled') : t('settingsDiagnostics.status.disabled')" with-dot />
                </div>
                <small v-if="selectedUser.display_name && selectedUser.display_name !== selectedUser.username">{{ selectedUser.username }}</small>
              </div>
            </div>
            <div class="settings-panel__actions">
              <Button variant="secondary" size="sm" :disabled="!canMutate" @click="openAccess(selectedUser)">{{ t('userAccess.edit') }}</Button>
              <ResourceMenu v-if="canWrite" :label="t('userAccess.accountActions')" :items="accountActions" :disabled="!canMutate" @action="handleAccountAction" />
            </div>
          </header>
          <dl class="settings-account-summary">
            <div><dt>{{ t('userAccess.pagesTitle') }}</dt><dd>{{ pageSummary }}</dd></div>
            <div><dt>{{ t('userAccess.operationsTitle') }}</dt><dd>{{ formatScopeSummary(selectedUser.scopes) }}</dd></div>
            <div><dt>{{ t('settingsDiagnostics.columns.projectVisibility') }}</dt><dd>{{ formatProjectVisibility(selectedUser.project_ids) }}</dd></div>
          </dl>
          <dl class="settings-account-metadata">
            <div><dt>{{ t('settingsDiagnostics.columns.lastLogin') }}</dt><dd>{{ formatDate(selectedUser.last_login_at) }}</dd></div>
            <div><dt>{{ t('userAccess.userId') }}</dt><dd class="settings-mono-value">{{ selectedUser.user_id }}</dd></div>
          </dl>
        </section>

        <div v-if="issuedToken" class="issued-token-panel">
          <div class="issued-token-panel__meta">
            <strong>{{ issuedToken.token_name }}</strong>
            <Button icon-only variant="ghost" size="sm" :aria-label="t('common.close')" @click="issuedToken = null"><X :size="15" /></Button>
          </div>
          <p>{{ t('settingsDiagnostics.plan.tokenStorageHint') }}</p>
          <div class="issued-token-panel__value">
            <input :value="issuedToken.token" :aria-label="t('settingsDiagnostics.fields.tokenPlaintext')" readonly />
            <Button variant="secondary" @click="copyIssuedToken"><Copy :size="16" />{{ t('settingsDiagnostics.actions.copyToken') }}</Button>
          </div>
        </div>

        <section class="settings-account-card settings-account-section">
          <header class="settings-account-section__heading">
            <h3>{{ t('settingsDiagnostics.sections.tokenManagement') }}</h3>
            <Button variant="secondary" size="sm" :disabled="!canMutate || tokensLoading" aria-haspopup="dialog" @click="openTokenForm">
              <KeyRound :size="15" />
              {{ t('settingsDiagnostics.actions.createToken') }}
            </Button>
          </header>
          <div class="resource-table settings-account-token-table">
            <table>
              <thead><tr><th>{{ t('settingsDiagnostics.columns.token') }}</th><th>{{ t('settingsDiagnostics.columns.status') }}</th><th>{{ t('settingsDiagnostics.columns.expiresAt') }}</th><th>{{ t('settingsDiagnostics.columns.lastUsedAt') }}</th><th>{{ t('settingsDiagnostics.columns.actions') }}</th></tr></thead>
              <tbody>
                <tr v-for="token in tokens" :key="token.token_id">
                  <td>
                    <div class="settings-account-token-name">
                      <span class="settings-account-token-name__label" :title="token.token_name">{{ token.token_name }}</span>
                      <span v-if="canWrite" class="settings-account-token-name__copy" :title="t(copyableToken(token) ? 'settingsDiagnostics.actions.copyToken' : 'settingsDiagnostics.plan.tokenValueUnavailable')">
                        <Button icon-only variant="ghost" size="sm" :aria-label="t('settingsDiagnostics.actions.copyToken')" :disabled="!copyableToken(token)" @click="copyListedToken(token)"><Copy :size="14" aria-hidden="true" /></Button>
                      </span>
                    </div>
                  </td>
                  <td><StatusBadge :tone="token.revoked_at ? 'neutral' : tokenExpired(token) ? 'warning' : 'success'" :label="tokenLabel(token)" /></td>
                  <td>{{ formatDate(token.expires_at) }}</td>
                  <td>{{ formatDate(token.last_used_at) }}</td>
                  <td><Button variant="ghost" size="sm" class="ui-button--row-danger" :disabled="!canMutate || Boolean(token.revoked_at) || tokensLoading" @click="requestRevokeToken(token)">{{ t('settingsDiagnostics.actions.revoke') }}</Button></td>
                </tr>
                <tr v-if="tokens.length === 0">
                  <td v-if="tokensLoading || tokensLoadFailed" colspan="5">
                    {{ t(tokensLoading ? 'settingsDiagnostics.plan.loading' : 'settingsDiagnostics.messages.tokensLoadFailed') }}
                  </td>
                  <td v-else colspan="5" class="settings-account-token-empty">
                    <span class="settings-account-token-empty__icon" role="img" :aria-label="t('settingsDiagnostics.emptyTokens')" :title="t('settingsDiagnostics.emptyTokens')">
                      <Inbox :size="24" aria-hidden="true" />
                    </span>
                  </td>
                </tr>
              </tbody>
            </table>
          </div>
        </section>

        <section class="settings-account-card settings-account-password settings-account-section__heading">
          <h3>{{ t('userAccess.accountPassword') }}</h3>
          <Button variant="secondary" size="sm" :disabled="!canMutate" aria-haspopup="dialog" @click="openPasswordForm">{{ t('settingsDiagnostics.actions.resetPassword') }}</Button>
        </section>
      </section>
      <div v-else class="settings-account-empty">{{ t(usersLoading ? 'settingsDiagnostics.plan.loading' : errorMessage ? 'settingsDiagnostics.messages.usersLoadFailed' : 'settingsDiagnostics.emptyUsers') }}</div>
    </div>

    <ConfirmDialog v-if="showCreateUser" :title="t('settingsDiagnostics.actions.createUser')" :confirm-label="t('settingsDiagnostics.actions.createUser')" :cancel-label="t('common.cancel')" confirm-variant="primary" size="wide" scroll-body initial-focus="first-field" :busy="mutationBusy" :confirm-disabled="!canMutate || Boolean(userAccessIssue(createAccess)) || !createUserForm.username || !createUserForm.password" @cancel="closeCreateUser" @confirm="createUser">
      <div class="form-grid settings-account-form">
        <label class="field"><span>{{ t('settingsDiagnostics.fields.username') }}</span><input v-model.trim="createUserForm.username" autocomplete="off" /></label>
        <label class="field"><span>{{ t('settingsDiagnostics.fields.displayName') }}</span><input v-model.trim="createUserForm.displayName" autocomplete="off" /></label>
        <label class="field field--wide"><span>{{ t('settingsDiagnostics.fields.password') }}</span><input v-model="createUserForm.password" type="password" autocomplete="new-password" required /></label>
      </div>
      <UserAccessForm v-model="createAccess" :inert="mutationBusy" />
      <label class="checkbox-field"><input v-model="createUserForm.issueToken" type="checkbox" /><span>{{ t('settingsDiagnostics.fields.issueDefaultToken') }}</span></label>
      <label v-if="createUserForm.issueToken" class="field"><span>{{ t('settingsDiagnostics.fields.defaultTokenName') }}</span><input v-model.trim="createUserForm.tokenName" /></label>
      <InlineError :message="errorMessage" />
    </ConfirmDialog>

    <ConfirmDialog v-if="showTokenForm && selectedUser" :title="t('settingsDiagnostics.actions.createToken')" :message="selectedUser.username" :confirm-label="t('settingsDiagnostics.actions.createToken')" :cancel-label="t('common.cancel')" confirm-variant="primary" initial-focus="first-field" :busy="mutationBusy" :confirm-disabled="!canMutate || tokensLoading || !validTokenTtl" @cancel="closeTokenForm" @confirm="createToken">
      <label class="field"><span>{{ t('settingsDiagnostics.fields.tokenName') }}</span><input v-model.trim="tokenForm.tokenName" :disabled="mutationBusy" autocomplete="off" /></label>
      <label class="field"><span>{{ t('settingsDiagnostics.fields.ttlHours') }}</span><input v-model.number="tokenForm.ttlHours" :disabled="mutationBusy" type="number" min="1" step="1" :placeholder="t('settingsDiagnostics.placeholders.permanentToken')" /></label>
      <p v-if="!validTokenTtl" class="settings-form-error" role="alert">{{ t('settingsDiagnostics.plan.invalidTtl') }}</p>
      <InlineError :message="errorMessage" />
    </ConfirmDialog>
    <ConfirmDialog v-if="showPasswordForm && selectedUser" :title="t('settingsDiagnostics.actions.resetPassword')" :message="selectedUser.username" :confirm-label="t('settingsDiagnostics.actions.resetPassword')" :cancel-label="t('common.cancel')" confirm-variant="primary" initial-focus="first-field" :busy="mutationBusy" :confirm-disabled="!canMutate || !passwordForm.newPassword" @cancel="closePasswordForm" @confirm="resetPassword">
      <label class="field"><span>{{ t('settingsDiagnostics.fields.newPassword') }}</span><input v-model="passwordForm.newPassword" :disabled="mutationBusy" type="password" autocomplete="new-password" required /></label>
      <label class="checkbox-field"><input v-model="passwordForm.revokeSessions" :disabled="mutationBusy" type="checkbox" /><span>{{ t('settingsDiagnostics.fields.revokeSessions') }}</span></label>
      <label class="checkbox-field"><input v-model="passwordForm.revokeUserTokens" :disabled="mutationBusy" type="checkbox" /><span>{{ t('settingsDiagnostics.fields.revokeUserTokens') }}</span></label>
      <InlineError :message="errorMessage" />
    </ConfirmDialog>
    <ConfirmDialog v-if="editingUser" :title="t('userAccess.edit')" :message="editingUser.display_name || editingUser.username" :confirm-label="t('startupPage.save')" :cancel-label="t('common.cancel')" confirm-variant="primary" size="wide" scroll-body initial-focus="first-field" :busy="mutationBusy" :confirm-disabled="!canMutate || accessConflict || Boolean(userAccessIssue(editAccess))" @cancel="editingUser = null" @confirm="saveAccess">
      <UserAccessForm v-model="editAccess" :inert="mutationBusy" />
      <InlineError :message="accessError" />
    </ConfirmDialog>

    <ConfirmDialog
      v-if="pendingDeleteUser"
      :title="t('common.confirmDelete')"
      :message="t('settingsDiagnostics.messages.confirmDeleteUser', { username: pendingDeleteUser.display_name || pendingDeleteUser.username })"
      :confirm-label="t('settingsDiagnostics.actions.delete')"
      :cancel-label="t('common.cancel')"
      :busy="mutationBusy"
      :confirm-disabled="!canMutate"
      @cancel="pendingDeleteUser = null"
      @confirm="removeUser"
    ><InlineError :message="errorMessage" /></ConfirmDialog>

    <ConfirmDialog
      v-if="pendingRevokeToken"
      :title="t('settingsDiagnostics.actions.revoke')"
      :message="t('settingsDiagnostics.messages.confirmRevokeToken', { tokenName: pendingRevokeToken.token_name })"
      :confirm-label="t('settingsDiagnostics.actions.revoke')"
      :cancel-label="t('common.cancel')"
      :busy="mutationBusy"
      :confirm-disabled="!canMutate"
      @cancel="pendingRevokeToken = null"
      @confirm="revokeToken"
    ><InlineError :message="errorMessage" /></ConfirmDialog>
    <ConfirmDialog v-if="pendingToggleUser" :title="toggleLabel" :message="t('settingsDiagnostics.plan.toggleBody', { action: toggleLabel, name: pendingToggleUser.display_name || pendingToggleUser.username })" :confirm-label="toggleLabel" :cancel-label="t('common.cancel')" :confirm-variant="pendingToggleUser.is_active ? 'danger' : 'primary'" :busy="mutationBusy" :confirm-disabled="!canMutate" @cancel="pendingToggleUser = null" @confirm="toggleUser">
      <InlineError :message="errorMessage" />
    </ConfirmDialog>
  </section>
</template>

<script setup lang="ts">
import { computed, onMounted, reactive, ref, watch } from 'vue'
import { Copy, Inbox, KeyRound, Power, RefreshCw, Trash2, UserPlus, UserRound, X } from '@lucide/vue'
import { useI18n } from 'vue-i18n'

import { useSessionStore } from '@/app/stores/session.store'
import { formatSystemDateTime } from '@/shared/formatters/date-time'
import type { LocalAuthUser } from '@/shared/contracts'
import Button from '@/shared/ui/components/Button.vue'
import ConfirmDialog from '@/shared/ui/components/ConfirmDialog.vue'
import ResourceMenu from '@/shared/ui/components/ResourceMenu.vue'
import UserAccessForm from './UserAccessForm.vue'
import { emptyUserAccess, userAccessDraft, userAccessIssue } from '../user-access-form'
import { firstAccessiblePath } from '@/platform/auth/page-access'
import { useRouter } from 'vue-router'
import { ApiError, getErrorMessage } from '@/shared/api/error'
import StatusBadge from '@/shared/ui/data-display/StatusBadge.vue'
import InlineError from '@/shared/ui/feedback/InlineError.vue'
import InlineMessage from '@/shared/ui/feedback/InlineMessage.vue'
import { isProtectedSoleAmvarUser } from '../account-protection'
import {
  createLocalAuthUser,
  createLocalAuthUserToken,
  deleteLocalAuthUser,
  listLocalAuthUserTokens,
  listLocalAuthUsers,
  resetLocalAuthUserPassword,
  revokeLocalAuthUserToken,
  updateLocalAuthUser,
  type LocalAuthIssuedUserToken,
  type LocalAuthUserToken,
} from '../services/local-auth-management.service'

const { t, te } = useI18n()
const sessionStore = useSessionStore()
const router = useRouter()
const createAccess = ref(emptyUserAccess())
const editingUser = ref<LocalAuthUser | null>(null)
const editAccess = ref(emptyUserAccess())
const accessConflict = ref(false)
const accessError = ref<string | null>(null)

const users = ref<LocalAuthUser[]>([])
const tokens = ref<LocalAuthUserToken[]>([])
const selectedUserId = ref<string | null>(null)
const issuedToken = ref<LocalAuthIssuedUserToken | null>(null)
const usersLoading = ref(false)
const tokensLoading = ref(false)
const errorMessage = ref<string | null>(null)
const statusMessage = ref<string | null>(null)
const mutationBusy = ref(false)
const unconfirmed = ref<{ secret: boolean; verified: boolean; check: () => Promise<boolean | null>; success: string } | null>(null)
const pendingToggleUser = ref<LocalAuthUser | null>(null)
const tokensLoadFailed = ref(false)
let tokenRequest = 0
const pendingDeleteUser = ref<LocalAuthUser | null>(null)
const pendingRevokeToken = ref<LocalAuthUserToken | null>(null)
const showCreateUser = ref(false)
const showTokenForm = ref(false)
const showPasswordForm = ref(false)

const createUserForm = reactive({
  username: '',
  displayName: '',
  password: '',
  issueToken: false,
  tokenName: 'default',
})
const tokenForm = reactive({ tokenName: 'default', ttlHours: null as number | null })
const passwordForm = reactive({ newPassword: '', revokeSessions: true, revokeUserTokens: false })

const canWrite = computed(() => sessionStore.hasScopes(['auth:write']))
const canMutate = computed(() => canWrite.value && !usersLoading.value && !mutationBusy.value && !unconfirmed.value)
const validTokenTtl = computed(() => tokenForm.ttlHours === null || String(tokenForm.ttlHours) === '' || Number.isSafeInteger(tokenForm.ttlHours) && tokenForm.ttlHours > 0)
const toggleLabel = computed(() => t(pendingToggleUser.value?.is_active ? 'settingsDiagnostics.actions.disable' : 'settingsDiagnostics.actions.enable'))
const currentUserId = computed(() => sessionStore.currentUser?.principal_id ?? '')
const selectedUser = computed(() => users.value.find((user) => user.user_id === selectedUserId.value) ?? null)
const isSelectedSoleAmvar = computed(() => isProtectedSoleAmvarUser(users.value, selectedUser.value?.user_id))
const deleteProtected = computed(() => {
  const user = selectedUser.value
  return user !== null && (isSelectedSoleAmvar.value || user.user_id === currentUserId.value || Boolean(user.metadata?.system_default_user))
})
const accountActions = computed(() => [
  {
    id: 'toggle', icon: Power,
    label: t(selectedUser.value?.is_active ? 'settingsDiagnostics.actions.disable' : 'settingsDiagnostics.actions.enable'),
    disabled: !canMutate.value || Boolean(isSelectedSoleAmvar.value && selectedUser.value?.is_active),
  },
  { id: 'delete', icon: Trash2, label: t('settingsDiagnostics.actions.delete'), danger: true, disabled: !canMutate.value || deleteProtected.value },
])
const pageSummary = computed(() => {
  const pages = selectedUser.value?.allowed_pages
  if (!pages) return t('userAccess.compatible')
  return pages.map(id => te(`userAccess.pages.${id}`) ? t(`userAccess.pages.${id}`) : id).join('、') || '—'
})

function handleAccountAction(action: string): void {
  if (!selectedUser.value) return
  if (action === 'toggle') requestToggleUser(selectedUser.value)
  if (action === 'delete') requestRemoveUser(selectedUser.value)
}

onMounted(() => { void loadUsers() })
watch([canWrite, currentUserId], ([allowed], [wasAllowed, previousId]) => {
  if ((wasAllowed && !allowed) || currentUserId.value !== previousId) {
    issuedToken.value = null
    closeCreateUser()
    editingUser.value = null
    pendingToggleUser.value = null
    pendingDeleteUser.value = null
    pendingRevokeToken.value = null
    closeTokenForm()
    closePasswordForm()
  }
})

async function loadUsers(): Promise<void> {
  if (usersLoading.value || mutationBusy.value) return
  usersLoading.value = true
  errorMessage.value = null
  try {
    if (unconfirmed.value) await checkUnconfirmed()
    await refreshUsers()
  } catch (error) {
    errorMessage.value = getErrorMessage(error)
  } finally {
    usersLoading.value = false
  }
}

async function refreshUsers(preferredId = selectedUserId.value): Promise<void> {
  const nextUsers = await listLocalAuthUsers()
  users.value = nextUsers
  const nextId = nextUsers.find(user => user.user_id === preferredId)?.user_id ?? nextUsers[0]?.user_id ?? null
  if (nextId !== selectedUserId.value) resetUserDetails()
  selectedUserId.value = nextId
  if (nextId) await loadTokens(nextId)
}

function resetUserDetails(): void {
  tokenRequest++
  tokens.value = []
  tokensLoading.value = false
  tokensLoadFailed.value = false
  editingUser.value = null
  issuedToken.value = null
  closeTokenForm()
  closePasswordForm()
}

async function selectUser(userId: string): Promise<void> {
  if (mutationBusy.value || selectedUserId.value === userId) return
  resetUserDetails()
  errorMessage.value = null
  statusMessage.value = null
  selectedUserId.value = userId
  await loadTokens(userId)
}

async function loadTokens(userId: string): Promise<void> {
  const request = ++tokenRequest
  tokensLoading.value = true
  tokensLoadFailed.value = false
  try {
    const loaded = await listLocalAuthUserTokens(userId)
    if (request === tokenRequest) tokens.value = loaded
  } catch (error) {
    if (request === tokenRequest) {
      tokensLoadFailed.value = true
      errorMessage.value = getErrorMessage(error)
    }
  } finally {
    if (request === tokenRequest) tokensLoading.value = false
  }
}

function openCreateUser(): void {
  if (!canMutate.value) return
  resetCreateUserForm()
  errorMessage.value = null
  showCreateUser.value = true
}

function closeCreateUser(): void {
  showCreateUser.value = false
  resetCreateUserForm()
}

async function createUser(): Promise<void> {
  if (!canMutate.value || userAccessIssue(createAccess.value) || !createUserForm.username || !createUserForm.password) return
  const username = createUserForm.username
  const tokenRequested = createUserForm.issueToken
  const expectedAccess = accessPayload(createAccess.value)
  const knownUsers = new Set(users.value.map(user => user.user_id))
  const actor = currentUserId.value
  await performMutation(async () => {
    const result = await createLocalAuthUser({
      username, password: createUserForm.password, display_name: createUserForm.displayName || null,
      ...expectedAccess,
      initial_user_token: tokenRequested
        ? { enabled: true, token_name: createUserForm.tokenName || 'default' }
        : { enabled: false },
    })
    closeCreateUser()
    users.value = [...users.value.filter(user => user.user_id !== result.user.user_id), result.user]
    resetUserDetails()
    selectedUserId.value = result.user.user_id
    if (actor === currentUserId.value && canWrite.value) issuedToken.value = result.initial_user_token ?? null
    await refreshAfterWrite(result.user.user_id)
  }, 'userCreated', async () => {
    const matches = (await listLocalAuthUsers()).filter(user => !knownUsers.has(user.user_id) && user.username === username && accessMatches(user, expectedAccess))
    return matches.length === 1 && !tokenRequested ? true : null
  }, tokenRequested, closeCreateUser)
}

function requestToggleUser(user: LocalAuthUser): void {
  if (!canMutate.value || user.is_active && isProtectedSoleAmvarUser(users.value, user.user_id)) return
  errorMessage.value = null
  pendingToggleUser.value = user
}

async function toggleUser(): Promise<void> {
  const user = pendingToggleUser.value
  if (!user || !canMutate.value || user.is_active && isProtectedSoleAmvarUser(users.value, user.user_id)) return
  const isActive = !user.is_active
  await performMutation(async () => {
    const updated = await updateLocalAuthUser(user.user_id, { is_active: isActive }, user.updated_at)
    users.value = users.value.map(item => item.user_id === updated.user_id ? updated : item)
    pendingToggleUser.value = null
    await refreshAfterWrite()
  }, isActive ? 'userEnabled' : 'userDisabled', async () => {
    const actual = (await listLocalAuthUsers()).find(item => item.user_id === user.user_id)
    return actual?.is_active === isActive || null
  }, false, () => { pendingToggleUser.value = null })
}

function requestRemoveUser(user: LocalAuthUser): void {
  if (!canMutate.value || deleteProtected.value) return
  errorMessage.value = null
  pendingDeleteUser.value = user
}

async function removeUser(): Promise<void> {
  const user = pendingDeleteUser.value
  if (!user || !canMutate.value || deleteProtected.value) return
  await performMutation(async () => {
    await deleteLocalAuthUser(user.user_id)
    pendingDeleteUser.value = null
    users.value = users.value.filter(item => item.user_id !== user.user_id)
    if (selectedUserId.value === user.user_id) {
      resetUserDetails()
      selectedUserId.value = users.value[0]?.user_id ?? null
    }
    await refreshAfterWrite()
  }, 'userDeleted', async () => {
    const latest = await listLocalAuthUsers()
    return !latest.some(item => item.user_id === user.user_id) || null
  }, false, () => { pendingDeleteUser.value = null })
}

function openTokenForm(): void {
  if (!canMutate.value || tokensLoading.value) return
  errorMessage.value = null
  showTokenForm.value = true
}

function closeTokenForm(): void {
  showTokenForm.value = false
  tokenForm.tokenName = 'default'
  tokenForm.ttlHours = null
}

async function createToken(): Promise<void> {
  const user = selectedUser.value
  if (!user || !canMutate.value || tokensLoading.value || !validTokenTtl.value) return
  const actor = currentUserId.value
  const tokenName = tokenForm.tokenName || 'default'
  await performMutation(async () => {
    const result = await createLocalAuthUserToken(user.user_id, {
      token_name: tokenName, ttl_hours: normalizeTtlHours(tokenForm.ttlHours),
    })
    if (selectedUserId.value === user.user_id && actor === currentUserId.value && canWrite.value) issuedToken.value = result
    closeTokenForm()
    await loadTokens(user.user_id)
  }, 'tokenCreated', async () => { await listLocalAuthUserTokens(user.user_id); return null }, true, closeTokenForm)
}

function requestRevokeToken(token: LocalAuthUserToken): void {
  if (!selectedUser.value || !canMutate.value || token.revoked_at) return
  errorMessage.value = null
  pendingRevokeToken.value = token
}

async function revokeToken(): Promise<void> {
  const user = selectedUser.value
  const token = pendingRevokeToken.value
  if (!user || !token || !canMutate.value || token.user_id !== user.user_id) return
  await performMutation(async () => {
    await revokeLocalAuthUserToken(user.user_id, token.token_id)
    if (issuedToken.value?.token_id === token.token_id) issuedToken.value = null
    pendingRevokeToken.value = null
    await loadTokens(user.user_id)
  }, 'tokenRevoked', async () => {
    const latest = await listLocalAuthUserTokens(user.user_id)
    return !!latest.find(item => item.token_id === token.token_id)?.revoked_at || null
  }, false, () => { pendingRevokeToken.value = null })
}

function openPasswordForm(): void {
  if (!canMutate.value) return
  errorMessage.value = null
  showPasswordForm.value = true
}

function closePasswordForm(): void {
  showPasswordForm.value = false
  passwordForm.newPassword = ''
  passwordForm.revokeSessions = true
  passwordForm.revokeUserTokens = false
}

async function resetPassword(): Promise<void> {
  const user = selectedUser.value
  if (!user || !canMutate.value || !passwordForm.newPassword) return
  const revokeUserTokens = passwordForm.revokeUserTokens
  await performMutation(async () => {
    await resetLocalAuthUserPassword(user.user_id, {
      new_password: passwordForm.newPassword,
      revoke_sessions: passwordForm.revokeSessions,
      revoke_user_tokens: revokeUserTokens,
    })
    if (revokeUserTokens) issuedToken.value = null
    closePasswordForm()
    await refreshAfterWrite()
  }, 'passwordReset', async () => { await listLocalAuthUsers(); return null }, true, closePasswordForm)
}

async function refreshAfterWrite(preferredId = selectedUserId.value): Promise<void> {
  try { await refreshUsers(preferredId) }
  catch { errorMessage.value = t('settingsDiagnostics.messages.usersLoadFailed') }
}

async function performMutation(
  write: () => Promise<void>,
  success: string,
  check: () => Promise<boolean | null>,
  secret: boolean,
  onUnknown: () => void,
  reportError = (message: string) => { errorMessage.value = message },
): Promise<void> {
  mutationBusy.value = true
  statusMessage.value = null
  errorMessage.value = null
  try {
    await write()
    statusMessage.value = t(success === 'accessSaved' ? 'userAccess.saved' : 'settingsDiagnostics.messages.' + success)
  } catch (error) {
    if (error instanceof ApiError && error.status >= 400 && error.status < 500 && error.status !== 408) {
      reportError(getErrorMessage(error))
      return
    }
    onUnknown()
    unconfirmed.value = { secret, verified: false, check, success }
    await checkUnconfirmed()
    await refreshAfterWrite()
  } finally { mutationBusy.value = false }
}

async function checkUnconfirmed(): Promise<void> {
  const pending = unconfirmed.value
  if (!pending) return
  try {
    if (await pending.check()) {
      unconfirmed.value = null
      statusMessage.value = t(pending.success === 'accessSaved' ? 'userAccess.saved' : 'settingsDiagnostics.messages.' + pending.success)
    } else pending.verified = true
  } catch {
    pending.verified = false
  }
}

function tokenExpired(token: LocalAuthUserToken): boolean {
  return !!token.expires_at && Date.parse(token.expires_at) <= Date.now()
}

function tokenLabel(token: LocalAuthUserToken): string {
  return t(token.revoked_at ? 'settingsDiagnostics.status.revoked'
    : tokenExpired(token) ? 'settingsDiagnostics.plan.expired' : 'settingsDiagnostics.status.enabled')
}

function copyableToken(token: LocalAuthUserToken): string | null {
  if (!canWrite.value || mutationBusy.value || tokensLoading.value || token.user_id !== selectedUserId.value || !selectedUser.value?.is_active || token.revoked_at || tokenExpired(token)) return null
  const issued = issuedToken.value
  if (issued?.token_id === token.token_id && issued.user_id === token.user_id) return issued.token

  // 只使用浏览器已有的、与此行标识一致的长期 Token。
  const principal = sessionStore.currentUser
  const { loginState, credentialKind } = sessionStore
  if (loginState !== 'auto-authenticated' && loginState !== 'authenticated') return null
  if (credentialKind !== 'user-token' || principal?.principal_id !== token.user_id || principal.auth_token_id !== token.token_id) return null
  return sessionStore.accessToken
}

async function copyListedToken(token: LocalAuthUserToken): Promise<void> {
  const value = copyableToken(token)
  if (value) await copyTokenValue(value)
}

async function copyIssuedToken(): Promise<void> {
  if (issuedToken.value) await copyTokenValue(issuedToken.value.token)
}

async function copyTokenValue(value: string): Promise<void> {
  try {
    await navigator.clipboard.writeText(value)
    statusMessage.value = t('settingsDiagnostics.messages.tokenCopied')
  } catch (error) {
    errorMessage.value = error instanceof Error ? error.message : t('settingsDiagnostics.messages.tokenCopyFailed')
  }
}

function formatProjectVisibility(value: string[]): string {
  const projects = sessionStore.bootstrap?.visible_projects ?? []
  return value.length > 0 ? value.map(id => projects.find(project => project.project_id === id)?.display_name || id).join(', ')
    : t('settingsDiagnostics.fields.allProjects')
}

function formatScopeSummary(value: string[]): string {
  if (value.includes('*')) return t('settingsDiagnostics.fields.allScopes')
  if (value.length === 0) return '-'
  return value.map(scope => te(`userAccess.operations.${scope}`) ? t(`userAccess.operations.${scope}`) : scope).join('、')
}

function formatDate(value?: string | null): string {
  return value ? formatSystemDateTime(value) : '-'
}

function normalizeTtlHours(value: number | null): number | null {
  return typeof value === 'number' && Number.isFinite(value) && value > 0 ? value : null
}

function resetCreateUserForm(): void {
  createUserForm.username = ''
  createUserForm.displayName = ''
  createUserForm.password = ''
  createAccess.value = emptyUserAccess()
  createUserForm.tokenName = 'default'
  createUserForm.issueToken = false
}
async function openAccess(user: LocalAuthUser): Promise<void> {
  if (!canMutate.value) return
  accessError.value = null
  accessConflict.value = false
  try {
    const latest = (await listLocalAuthUsers()).find(item => item.user_id === user.user_id)
    if (selectedUserId.value !== user.user_id || !canMutate.value) return
    if (!latest) { await loadUsers(); return }
    editAccess.value = userAccessDraft(latest)
    editingUser.value = latest
  } catch (error) { errorMessage.value = error instanceof Error ? error.message : String(error) }
}
function accessPayload(draft: typeof editAccess.value) {
  return {
    allowed_pages: draft.pages === null ? null : [...draft.pages],
    scopes: [...draft.scopes],
    project_ids: draft.allProjects ? [] : [...draft.projectIds],
  }
}

function accessMatches(user: LocalAuthUser, expected: ReturnType<typeof accessPayload>): boolean {
  const same = (left: string[], right: string[]) => left.length === right.length && right.every(item => left.includes(item))
  const actualPages = user.allowed_pages ?? null
  return same(user.scopes, expected.scopes) && same(user.project_ids, expected.project_ids)
    && (actualPages === null || expected.allowed_pages === null
      ? actualPages === expected.allowed_pages : same(actualPages, expected.allowed_pages))
}

async function saveAccess(): Promise<void> {
  const user = editingUser.value
  if (!user || !canMutate.value || accessConflict.value || userAccessIssue(editAccess.value)) return
  accessError.value = null
  const expected = accessPayload(editAccess.value)
  await performMutation(async () => {
    let updated: LocalAuthUser
    try {
      updated = await updateLocalAuthUser(user.user_id, expected, user.updated_at)
    } catch (error) {
      if (error instanceof ApiError && [409, 412].includes(error.status)) {
        accessConflict.value = true
        throw new ApiError(error.status, { message: t('settingsDiagnostics.plan.conflict') })
      }
      throw error
    }
    users.value = users.value.map(item => item.user_id === updated.user_id ? updated : item)
    editingUser.value = null
    await refreshOwnPermissions(user.user_id)
  }, 'accessSaved', async () => {
    const latest = (await listLocalAuthUsers()).find(item => item.user_id === user.user_id)
    if (!latest || !accessMatches(latest, expected)) return null
    await refreshOwnPermissions(user.user_id)
    return true
  }, false, () => { editingUser.value = null }, message => { accessError.value = message })
}

async function refreshOwnPermissions(userId: string): Promise<void> {
  if (userId !== currentUserId.value) return
  try {
    await sessionStore.refreshPermissions({ afterMutation: true })
    if (!sessionStore.currentUser?.scopes.some(scope => ['*', 'auth:*', 'auth:read'].includes(scope))
      || sessionStore.currentUser.allowed_pages && !sessionStore.currentUser.allowed_pages.includes('settings-accounts')) {
      await router.replace(firstAccessiblePath(sessionStore.currentUser))
    }
  } catch {
    errorMessage.value = t('settingsDiagnostics.messages.usersLoadFailed')
  }
}

</script>
