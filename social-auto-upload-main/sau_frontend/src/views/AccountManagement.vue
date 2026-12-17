<template>
  <div class="account-management">
    <header v-if="!embedded" class="page-heading">
      <div class="page-heading__copy">
        <h1>账号</h1>
      </div>
    </header>
    <header v-else class="account-intro">
      <div>
        <h2>媒体账号登录</h2>
        <p>在这里添加抖音、小红书、视频号等平台账号。点击“添加账号”完成扫码或验证后，账号会用于内容发布、私信同步和数据统计。</p>
      </div>
    </header>
    
    <section class="account-tabs panel">
      <el-tabs v-model="activeTab" class="account-tabs-nav">
        <el-tab-pane
          v-for="tab in accountTabs"
          :key="tab.name"
          :label="tab.label"
          :name="tab.name"
        />
      </el-tabs>
      <div class="account-list-container">
            <div class="account-toolbar">
              <div class="account-search">
              <el-input
                v-model="searchKeyword"
                placeholder="搜索账号"
                prefix-icon="Search"
                clearable
              />
              </div>
              <div class="action-buttons">
                <el-switch
                  v-model="attentionOnly"
                  active-text="只看异常"
                  inline-prompt
                />
                <el-button type="primary" @click="handleAddAccount">
                  <el-icon><Plus /></el-icon>
                  添加账号
                </el-button>
                <el-button @click="fetchAccounts" :loading="false">
                  <el-icon :class="{ 'is-loading': appStore.isAccountRefreshing }"><Refresh /></el-icon>
                  {{ appStore.isAccountRefreshing ? '刷新中' : '刷新状态' }}
                </el-button>
                <el-button :loading="checkingAll" @click="checkAllAccounts">批量检查</el-button>
              </div>
            </div>

            <div v-if="filterActive" class="account-filter-hint">
              <span>
                当前筛选：{{ String(searchKeyword || '').trim() ? `“${String(searchKeyword).trim()}”` : '只看异常' }}
                · 共 {{ totalAccountCount }} 个账号，显示 {{ activeAccounts.length }} 个
              </span>
              <el-button link size="small" @click="clearAccountFilters">清除筛选</el-button>
            </div>

            <div v-if="activeAccounts.length > 0" class="account-list">
              <el-table :data="activeAccounts" row-key="id" class="account-table">
                <el-table-column label="账号" min-width="190">
                  <template #default="scope">
                    <div class="account-identity">
                      <el-avatar
                        :size="36"
                        class="account-avatar"
                        :style="{ background: 'linear-gradient(135deg, #a64b2a, #7b321d)' }"
                      >{{ avatarText(scope.row.name) }}</el-avatar>
                      <div class="account-copy">
                        <div class="account-title">
                          <strong>{{ scope.row.name }}</strong>
                          <el-tag size="small" effect="plain">{{ scope.row.platform }}</el-tag>
                        </div>
                        <span class="account-meta">{{ scope.row.identity || '身份待识别' }}</span>
                      </div>
                    </div>
                  </template>
                </el-table-column>
                <el-table-column label="运行状态" width="100">
                  <template #default="scope">
                    <div class="runtime-cell">
                      <button
                        class="status-value"
                        :class="statusClass(scope.row.status)"
                        :disabled="!isStatusClickable(scope.row.status)"
                        :aria-label="isStatusClickable(scope.row.status) ? '账号异常，重新登录' : scope.row.status"
                        @click="handleStatusClick(scope.row)"
                      >
                        <el-icon v-if="scope.row.status === '验证中'" class="is-loading"><Loading /></el-icon>
                        <span v-else class="status-square" aria-hidden="true" />
                        {{ scope.row.status }}
                      </button>
                      <el-tooltip
                        :disabled="!scope.row.automation?.reason"
                        :content="scope.row.automation?.reason || '自动动作正常'"
                        placement="top"
                      >
                        <el-tag
                          :type="scope.row.automation?.paused ? 'danger' : 'success'"
                          effect="plain"
                          size="small"
                        >{{ scope.row.automation?.paused ? '自动已暂停' : '自动运行中' }}</el-tag>
                      </el-tooltip>
                    </div>
                  </template>
                </el-table-column>
                <el-table-column label="健康与保活" min-width="240">
                  <template #default="scope">
                    <div class="health-session-cell">
                      <div class="health-summary">
                        <span class="session-days" :class="sessionDaysClass(scope.row)">
                          {{ sessionDaysText(scope.row) }}
                        </span>
                        <span class="health-separator" aria-hidden="true" />
                        <span class="check-time">{{ shortTime(scope.row.lastCheckAt) || '未校验' }}</span>
                        <el-tooltip
                          v-if="scope.row.failReason"
                          :content="scope.row.failReason"
                          placement="top"
                        >
                          <span class="health-note is-danger">异常原因</span>
                        </el-tooltip>
                        <el-button
                          link
                          size="small"
                          :loading="checkingAccountId === scope.row.id"
                          @click="handleCheckAccount(scope.row)"
                        >复检</el-button>
                      </div>
                      <div class="health-detail">
                        <span>{{ accountIssueText(scope.row) || sessionOutcomeText(scope.row) }}</span>
                        <span v-if="isSharedSession(scope.row)">共用登录</span>
                        <span class="health-detail-spacer" />
                        <el-tooltip :content="sessionTooltip(scope.row)" placement="top">
                          <el-button link size="small">会话详情</el-button>
                        </el-tooltip>
                        <el-button
                          link
                          size="small"
                          :loading="touchingAccountId === scope.row.id"
                          :disabled="!accountStore.keeper.enabled || scope.row.automation?.paused"
                          @click="handleTouchSession(scope.row)"
                        >续期</el-button>
                      </div>
                    </div>
                  </template>
                </el-table-column>
                <el-table-column label="能力" width="205">
                  <template #default="scope">
                    <div class="capability-cell">
                      <div v-if="attentionCapabilities(scope.row).length" class="capability-grid">
                        <el-tooltip
                          v-for="capability in attentionCapabilities(scope.row)"
                          :key="capability.key"
                          :content="capability.reason || capability.label"
                          placement="top"
                        >
                          <span class="capability-pill" :class="`is-${capability.state}`">
                            <span class="capability-name">{{ capability.label }}</span>
                            <span class="capability-state">{{ capability.stateLabel }}</span>
                          </span>
                        </el-tooltip>
                      </div>
                      <span v-else class="capability-summary">{{ accountCapabilities(scope.row).length }} 项正常</span>
                      <el-button
                        v-if="needsDmProbe(scope.row)"
                        link
                        size="small"
                        class="dm-probe-button"
                        :loading="dmProbingId === scope.row.id"
                        @click="handleProbeDm(scope.row)"
                      >检测私信</el-button>
                      <!-- 发布自检：登录正常 ≠ 能发布（实名/开通/降权/改版都会挡住） -->
                      <el-tooltip :content="publishCheckTooltip(scope.row)" placement="top">
                        <el-button
                          link
                          size="small"
                          class="dm-probe-button"
                          :loading="publishCheckingId === scope.row.id"
                          :disabled="scope.row.automation?.paused"
                          @click="handlePublishCheck(scope.row)"
                        >发布自检</el-button>
                      </el-tooltip>
                      <el-tag
                        v-if="scope.row.publishCheck?.outcome"
                        size="small"
                        class="publish-check-tag"
                        :type="publishCheckTagType(scope.row)"
                      >{{ publishCheckLabel(scope.row) }}</el-tag>
                    </div>
                  </template>
                </el-table-column>
                <el-table-column label="操作" width="160" align="right">
                  <template #default="scope">
                    <div class="row-actions">
                      <el-button size="small" @click="handleEdit(scope.row)">编辑</el-button>
                      <el-dropdown trigger="click" @command="command => handleMoreCommand(command, scope.row)">
                        <el-button size="small">
                          更多
                          <el-icon><ArrowDown /></el-icon>
                        </el-button>
                        <template #dropdown>
                          <el-dropdown-menu>
                            <el-dropdown-item command="download">下载 Cookie</el-dropdown-item>
                            <el-dropdown-item command="upload">上传 Cookie</el-dropdown-item>
                            <el-dropdown-item command="environment">发布环境</el-dropdown-item>
                            <el-dropdown-item
                              :command="scope.row.automation?.paused ? 'resume-automation' : 'pause-automation'"
                            >
                              {{ scope.row.automation?.paused ? '恢复自动动作' : '暂停自动动作' }}
                            </el-dropdown-item>
                            <el-dropdown-item v-if="scope.row.platform === '视频号'" command="seed">补登频道</el-dropdown-item>
                            <el-dropdown-item v-if="INTERACTIVE_PLATFORMS[scope.row.platform]" command="relogin">
                              {{ scope.row.platform === '小红书' ? '重新登录主站' : '重新登录' }}
                            </el-dropdown-item>
                            <el-dropdown-item command="delete" divided class="danger-item">删除账号</el-dropdown-item>
                          </el-dropdown-menu>
                        </template>
                      </el-dropdown>
                    </div>
                  </template>
                </el-table-column>
              </el-table>

              <div class="account-mobile-list" aria-label="账号卡片列表">
                <article
                  v-for="account in activeAccounts"
                  :key="account.id"
                  class="account-mobile-card"
                  :class="{ 'is-attention': accountNeedsAttention(account) }"
                >
                  <header class="account-mobile-card__head">
                    <div class="account-identity">
                      <el-avatar
                        :size="38"
                        class="account-avatar"
                        :style="{ background: 'linear-gradient(135deg, #a64b2a, #7b321d)' }"
                      >{{ avatarText(account.name) }}</el-avatar>
                      <div class="account-copy">
                        <div class="account-title">
                          <strong>{{ account.name }}</strong>
                          <el-tag size="small" effect="plain">{{ account.platform }}</el-tag>
                        </div>
                        <span class="account-meta">{{ account.identity || '身份待识别' }}</span>
                      </div>
                    </div>
                    <div class="account-mobile-status">
                      <button
                        class="status-value"
                        :class="statusClass(account.status)"
                        :disabled="!isStatusClickable(account.status)"
                        :aria-label="isStatusClickable(account.status) ? '账号异常，重新登录' : account.status"
                        @click="handleStatusClick(account)"
                      >
                        <el-icon v-if="account.status === '验证中'" class="is-loading"><Loading /></el-icon>
                        <span v-else class="status-square" aria-hidden="true" />
                        {{ account.status }}
                      </button>
                      <el-tag
                        :type="account.automation?.paused ? 'danger' : 'success'"
                        effect="plain"
                        size="small"
                      >{{ account.automation?.paused ? '自动已暂停' : '自动运行中' }}</el-tag>
                    </div>
                  </header>

                  <p v-if="accountIssueText(account)" class="account-mobile-issue">
                    {{ accountIssueText(account) }}
                  </p>

                  <div class="account-mobile-health">
                    <div>
                      <span>登录窗口</span>
                      <strong :class="sessionDaysClass(account)">{{ sessionDaysText(account) }}</strong>
                    </div>
                    <div>
                      <span>上次校验</span>
                      <strong>{{ shortTime(account.lastCheckAt) || '尚未校验' }}</strong>
                    </div>
                    <div>
                      <span>保活结果</span>
                      <strong>{{ sessionOutcomeText(account) }}</strong>
                    </div>
                  </div>

                  <details v-if="attentionCapabilities(account).length" class="account-mobile-capabilities">
                    <summary>{{ attentionCapabilities(account).length }} 项能力需关注</summary>
                    <ul>
                      <li v-for="capability in attentionCapabilities(account)" :key="capability.key">
                        <span>{{ capability.label }} · {{ capability.stateLabel }}</span>
                        <em>{{ capability.reason || '暂无说明' }}</em>
                      </li>
                    </ul>
                  </details>
                  <p v-else class="account-mobile-ok">已接入能力正常</p>

                  <footer class="account-mobile-actions">
                    <el-button size="small" :loading="checkingAccountId === account.id" @click="handleCheckAccount(account)">复检</el-button>
                    <el-button v-if="needsDmProbe(account)" size="small" :loading="dmProbingId === account.id" @click="handleProbeDm(account)">检测私信</el-button>
                    <el-button size="small" :loading="publishCheckingId === account.id" @click="handlePublishCheck(account)">发布自检</el-button>
                    <el-button size="small" @click="handleEdit(account)">编辑</el-button>
                    <el-dropdown trigger="click" @command="command => handleMoreCommand(command, account)">
                      <el-button size="small">
                        更多
                        <el-icon><ArrowDown /></el-icon>
                      </el-button>
                      <template #dropdown>
                        <el-dropdown-menu>
                          <el-dropdown-item command="download">下载 Cookie</el-dropdown-item>
                          <el-dropdown-item command="upload">上传 Cookie</el-dropdown-item>
                          <el-dropdown-item command="environment">发布环境</el-dropdown-item>
                          <el-dropdown-item
                            :command="account.automation?.paused ? 'resume-automation' : 'pause-automation'"
                          >
                            {{ account.automation?.paused ? '恢复自动动作' : '暂停自动动作' }}
                          </el-dropdown-item>
                          <el-dropdown-item v-if="account.platform === '视频号'" command="seed">补登频道</el-dropdown-item>
                          <el-dropdown-item v-if="INTERACTIVE_PLATFORMS[account.platform]" command="relogin">
                            {{ account.platform === '小红书' ? '重新登录主站' : '重新登录' }}
                          </el-dropdown-item>
                          <el-dropdown-item command="delete" divided class="danger-item">删除账号</el-dropdown-item>
                        </el-dropdown-menu>
                      </template>
                    </el-dropdown>
                  </footer>
                </article>
              </div>
            </div>

            <div v-else class="empty-data">
              <el-empty :description="tabEmptyText" />
            </div>
      </div>
    </section>
    
    <!-- 添加/编辑账号对话框 -->
    <el-dialog
      v-model="dialogVisible"
      :title="reLoginMode ? '重新登录账号' : (dialogType === 'add' ? '添加账号' : '编辑账号')"
      :width="interactiveLoginActive ? 'min(1080px, 94vw)' : '500px'"
      :close-on-click-modal="false"
      :close-on-press-escape="!sseConnecting && !interactiveLoginActive"
      :show-close="!sseConnecting && !interactiveLoginActive"
      @closed="closeInteractiveLogin"
    >
      <el-form :model="accountForm" label-width="80px" :rules="rules" ref="accountFormRef">
        <el-form-item label="平台" prop="platform">
          <el-select 
            v-model="accountForm.platform" 
            placeholder="请选择平台" 
            style="width: 100%"
            :disabled="dialogType === 'edit' || sseConnecting"
            @change="handleLoginPlatformChange"
          >
            <el-option
              v-for="platform in platformOptions"
              :key="platform"
              :label="platform"
              :value="platform"
            />
          </el-select>
        </el-form-item>
        <el-form-item label="账号名称备注" prop="name">
          <el-input 
            v-model="accountForm.name" 
            placeholder="选填，不填将自动生成名称"
            :disabled="sseConnecting"
          />
        </el-form-item>
        <el-form-item
          v-if="dialogType === 'add' && !reLoginMode && INTERACTIVE_PLATFORMS[accountForm.platform]"
          label="登录到"
        >
          <div class="login-target">
            <el-radio-group
              v-model="loginTarget"
              :disabled="sseConnecting || interactiveLoginActive"
              @change="handleLoginTargetChange"
            >
              <el-radio value="new">新建账号</el-radio>
              <el-radio value="existing" :disabled="!slotAccounts.length">
                覆盖已有账号
                <template v-if="slotAccounts.length">（{{ slotAccounts.length }}）</template>
              </el-radio>
            </el-radio-group>
            <el-select
              v-if="loginTarget === 'existing'"
              v-model="selectedSlotId"
              class="login-target-select"
              placeholder="请选择要覆盖的账号"
              :loading="slotLoading"
              :disabled="sseConnecting || interactiveLoginActive"
              @change="handleSlotChange"
            >
              <el-option
                v-for="slot in slotAccounts"
                :key="slot.id"
                :value="slot.id"
                :label="`${slot.name}（${slot.statusText}）`"
              />
            </el-select>
            <div v-if="loginTarget === 'existing'" class="login-target-hint">
              覆盖登录只刷新该账号的 Cookie，账号 ID 与历史发布记录保持不变。
            </div>
            <div v-else-if="slotAccounts.length" class="login-target-hint">
              该平台已有 {{ slotAccounts.length }} 个账号，要更新其中一个请选「覆盖已有账号」。
            </div>
          </div>
        </el-form-item>
        <el-form-item
          v-if="interactiveLoginPlatform && (dialogType === 'add' || reLoginMode)"
          label="登录方式"
        >
          <div class="official-login-note">
            <strong>{{ interactiveLoginPlatform }}官方登录窗口</strong>
            <span>扫码、短信验证码、密码和滑块验证都在该窗口内完成，与直接打开{{ interactiveLoginPlatform }}官方页面一致。</span>
            <span v-if="interactiveLoginPlatform === '视频号'">
              一次扫码就够了：登录后如果这个微信还管理着其它视频号，请在上方窗口左上角切换到下一个频道，
              系统会用<strong>同一个会话</strong>逐个保存；全部完成后点「完成并关闭」。
              不要为每个视频号单独扫一次码——微信只保留最近一次登录的会话，会把先前登录的号挤下线。
            </span>
            <!-- 对标蚁小二：授权入口直接告诉用户"能保活多久" -->
            <span class="keepalive-note">
              保活：系统每 <strong>{{ currentKeepalive.touchHours }}</strong> 小时自动访问一次平台，刷新设备票据；
              登录窗口<strong>{{ currentKeepalive.windowText }}</strong>；
              剩余不足 <strong>{{ currentKeepalive.warnDays }}</strong> 天开始预警，到期需重新扫码。
            </span>
          </div>
        </el-form-item>

        <div v-if="interactiveLoginActive || interactiveLoginStatus" class="interactive-login-panel">
          <div class="interactive-login-status" :class="interactiveLoginStatus">
            <span>{{ interactiveLoginMessage }}</span>
            <el-button
              v-if="interactiveLoginStatus === 'failed' || interactiveLoginStatus === 'expired'"
              type="primary"
              size="small"
              @click="retryInteractiveLogin"
            >重新打开</el-button>
            <el-button
              v-if="interactiveLoginStatus === 'collecting' && interactiveLoginPlatform === '视频号'"
              size="small"
              @click="switchTencentChannel"
            >切换频道</el-button>
            <el-button
              v-if="interactiveLoginStatus === 'collecting'"
              type="success"
              size="small"
              @click="finishInteractiveLogin"
            >完成并关闭</el-button>
          </div>
          <div
            v-if="interactiveBrowserLive"
            class="remote-browser-stage"
            :class="{ dragging: remotePointerDown }"
            :style="remoteStageStyle"
          >
            <img
              ref="interactiveImageRef"
              v-if="interactiveFrameUrl"
              :src="interactiveFrameUrl"
              :alt="`${interactiveLoginPlatform || '官方'}登录窗口`"
              draggable="false"
              @pointerdown.prevent="startRemotePointer"
              @pointermove.prevent="moveRemotePointer"
              @pointerup.prevent="endRemotePointer"
              @pointercancel="endRemotePointer"
              @wheel.prevent="scrollRemoteBrowser"
              :style="remoteImageStyle"
            />
            <div v-else class="remote-browser-loading">
              <el-icon class="is-loading"><Refresh /></el-icon>
              <span>正在载入{{ interactiveLoginPlatform || '官方' }}登录页...</span>
            </div>
          </div>
          <div
            v-if="interactiveBrowserLive"
            class="remote-browser-controls"
          >
            <el-input
              v-model="remoteInputText"
              maxlength="128"
              placeholder="先点击上方手机号或密码框，再在这里输入内容"
              @keyup.enter="sendRemoteText"
            >
              <template #append>
                <el-button @click="sendRemoteText">输入到登录框</el-button>
              </template>
            </el-input>
            <div class="remote-key-row">
              <el-button size="small" @click="sendRemoteKey('Tab')">Tab</el-button>
              <el-button size="small" @click="sendRemoteKey('Backspace')">退格</el-button>
              <el-button size="small" @click="sendRemoteKey('Enter')">Enter</el-button>
              <el-button size="small" @click="reloadRemoteBrowser">刷新页面</el-button>
              <span>滑块验证可直接在上方画面中拖动。</span>
            </div>
          </div>
          <div
            v-if="interactiveBrowserLive"
            class="remote-zoom-row"
          >
            <span class="remote-zoom-label">画面缩放</span>
            <el-button size="small" @click="zoomRemoteOut">缩小</el-button>
            <span class="remote-zoom-value">{{ Math.round(remoteZoom * 100) }}%</span>
            <el-button size="small" @click="zoomRemoteIn">放大</el-button>
            <el-button size="small" text @click="resetRemoteZoom">重置</el-button>
            <span class="remote-zoom-hint">放大后拖动画面下方的滚动条查看，二维码更清晰</span>
          </div>
        </div>
        
        <!-- 二维码显示区域 -->
        <div v-if="!interactiveLoginActive && (sseConnecting || loginStatus)" class="qrcode-container">
          <div v-if="needSecondVerify && !loginStatus" class="verify-wrapper">
            <p class="qrcode-tip">
              {{ directSmsFlow ? '短信验证码已请求发送，请输入验证码完成登录' : '抖音要求短信二次验证，请按提示完成' }}
            </p>
            <el-input
              v-if="!directSmsFlow"
              v-model="verifyPhone"
              placeholder="请输入手机号"
              :disabled="verifyStage !== 'phone' || verifySubmitting"
            />
            <el-input
              v-model="verifyCode"
              placeholder="请输入短信验证码"
              :disabled="verifyStage !== 'code' || verifySubmitting"
            />
            <el-button
              v-if="verifyStage === 'phone'"
              type="primary"
              :loading="verifySubmitting"
              :disabled="verifySubmitting || verifyCooldown > 0"
              @click="submitSecondVerify('phone')"
            >
              {{ verifyCooldown > 0 ? `${verifyCooldown} 秒后可重新发送` : '发送验证码' }}
            </el-button>
            <el-button
              v-else
              type="primary"
              :loading="verifySubmitting"
              :disabled="verifySubmitting"
              @click="submitSecondVerify('code')"
            >
              {{ directSmsFlow ? '登录' : '提交验证' }}
            </el-button>
            <p class="verify-hint">
              {{ verifySubmitted
                ? '验证码已提交，正在等待抖音确认登录。正常需要几秒钟；若平台弹出安全验证，请完成后再等待结果。'
                : directSmsFlow && loginStatus !== '500'
                  ? '若登录浏览器出现安全验证，请先在该浏览器中完成，完成后这里会自动确认登录。'
                  : '若长时间收不到短信，请确认该手机号已绑定当前抖音账号。' }}
            </p>
          </div>
          <div v-else-if="qrCodeData && !loginStatus" class="qrcode-wrapper">
            <p class="qrcode-tip">二维码已生成，请在 120 秒内使用对应平台 APP 扫码</p>
            <img :src="qrCodeData" alt="登录二维码" class="qrcode-image" :style="qrImageStyle" />
            <div class="qr-zoom-row">
              <el-button size="small" @click="zoomQrOut">缩小</el-button>
              <span class="qr-zoom-value">{{ Math.round(qrZoom * 100) }}%</span>
              <el-button size="small" @click="zoomQrIn">放大</el-button>
              <el-button size="small" text @click="resetQrZoom">重置</el-button>
            </div>
            <el-button
              class="refresh-qrcode-button"
              type="info"
              text
              bg
              @click="refreshLogin"
            >
              <el-icon><Refresh /></el-icon>
              二维码过期？刷新二维码
            </el-button>
            <p v-if="loginProgressText" class="qrcode-progress">
              <el-icon class="is-loading"><Refresh /></el-icon>
              <span>{{ loginProgressText }}</span>
            </p>
          </div>
          <div v-else-if="!qrCodeData && !loginStatus" class="loading-wrapper">
            <el-icon v-if="!loginProgressText" class="is-loading"><Refresh /></el-icon>
            <span>{{ loginProgressText || (loginMethod === 'qr' ? '请求中...' : '正在登录抖音...') }}</span>
          </div>
          <div v-else-if="loginStatus === '200'" class="success-wrapper">
            <el-icon><CircleCheckFilled /></el-icon>
            <span>添加成功</span>
          </div>
          <div v-else-if="loginStatus === '500'" class="error-wrapper">
            <el-icon><CircleCloseFilled /></el-icon>
            <span>{{ loginErrorMessage || (loginMethod === 'qr' ? '登录失败或扫码超时，请重新发起登录' : '登录失败，请检查手机号、密码或验证码') }}</span>
          </div>
        </div>
      </el-form>
      <template #footer>
        <span class="dialog-footer">
          <el-button @click="cancelLogin">取消</el-button>
          <el-button 
            type="primary" 
            @click="submitAccountForm" 
            :loading="interactiveLoginStarting || (sseConnecting && !qrCodeData)"
            :disabled="sseConnecting || interactiveLoginActive"
          >
            {{
              interactiveLoginActive
                ? '请在官方窗口完成登录'
                : interactiveLoginStarting
                  ? '正在打开官方窗口'
                  : sseConnecting
                ? (loginMethod === 'qr' ? (qrCodeData ? '等待扫码' : '获取二维码') : '登录中')
                : (dialogType === 'edit' && !reLoginMode
                  ? '保存'
                  : INTERACTIVE_PLATFORMS[accountForm.platform]
                    ? `打开${accountForm.platform}官方登录窗口`
                    : '确认')
            }}
          </el-button>
        </span>
      </template>
    </el-dialog>

    <el-dialog v-model="environmentVisible" title="账号独立运行环境" width="560px">
      <div v-if="environmentAccount" class="environment-summary">
        <strong>{{ environmentAccount.name }}</strong>
        <span>每个账号使用独立 Chromium 用户目录，Cookie、localStorage、IndexedDB 和缓存不会串号。</span>
        <el-tag :type="environmentForm.profileExists ? 'success' : 'info'" effect="plain">
          {{ environmentForm.profileExists ? '持久目录已建立' : '首次运行自动建立' }}
        </el-tag>
      </div>
      <el-form :model="environmentForm" label-width="94px" v-loading="environmentLoading">
        <el-form-item label="代理地址">
          <el-input v-model="environmentForm.proxyServer" placeholder="http://127.0.0.1:7890 或 socks5://host:port" />
        </el-form-item>
        <el-form-item label="代理用户名">
          <el-input v-model="environmentForm.proxyUsername" autocomplete="off" />
        </el-form-item>
        <el-form-item label="代理密码">
          <el-input v-model="environmentForm.proxyPassword" type="password" show-password autocomplete="new-password" placeholder="留空表示保持原密码" />
        </el-form-item>
        <el-alert
          type="info"
          :closable="false"
          show-icon
          title="代理只作用于该账号的登录、巡检和发布会话；留空代理地址表示直连。"
        />
        <el-form-item label="出口验证">
          <div class="egress-panel">
            <div class="egress-grid">
              <span>HTTP 私信</span>
              <span :class="egressForm.httpIp ? 'egress-ip' : 'egress-muted'">
                {{ egressForm.httpIp || '尚未验证' }}
              </span>
              <span>浏览器</span>
              <span :class="egressForm.browserIp ? 'egress-ip' : 'egress-muted'">
                {{ egressForm.browserIp || '尚未验证' }}
              </span>
            </div>
            <div class="egress-actions">
              <el-tag
                v-if="egressForm.httpIp && egressForm.browserIp"
                :type="egressForm.match ? 'success' : 'danger'"
                effect="plain"
                size="small"
              >
                {{ egressForm.match ? '两个通道同出口' : '两个通道出口不一致' }}
              </el-tag>
              <el-tag v-else type="info" effect="plain" size="small">待完整验证</el-tag>
              <el-button
                size="small"
                :loading="egressVerifying"
                @click="verifyProxyEgress"
              >验证双出口</el-button>
            </div>
            <span
              v-if="egressForm.httpError"
              class="egress-error"
              :title="egressForm.httpError"
            >HTTP：{{ egressForm.httpError }}</span>
            <span
              v-if="egressForm.browserError"
              class="egress-error"
              :title="egressForm.browserError"
            >浏览器：{{ egressForm.browserError }}</span>
            <span class="egress-hint">浏览器验证使用该账号持久 Profile、指纹与代理；环境被占用时会单独提示。</span>
          </div>
        </el-form-item>
        <el-divider content-position="left">发布通道</el-divider>
        <div class="transport-list" v-loading="environmentLoading">
          <div class="transport-item" v-for="item in transportRows" :key="item.platformType">
            <div class="transport-head">
              <span class="transport-name">{{ transportPlatformName(item.platformType) }}</span>
              <el-tag :type="item.hybridEnabled ? 'success' : 'info'" effect="plain" size="small">
                {{ item.hybridEnabled ? 'API 直发可用' : '页面自动化' }}
              </el-tag>
              <el-tag v-if="item.templateReady" type="success" size="small" effect="dark">
                模板已就绪
              </el-tag>
            </div>
            <span class="transport-desc">{{ item.description }}</span>
            <span class="transport-desc" v-if="item.templateReady">
              模板录制于 {{ item.templateCreatedAt }}，发布时直接调用平台接口创建作品。
            </span>
          </div>
          <el-empty v-if="!transportRows.length" description="暂无发布通道信息" :image-size="60" />
        </div>
      </el-form>
      <template #footer>
        <el-button @click="environmentVisible = false">取消</el-button>
        <el-button
          v-if="transportHasTemplate"
          :loading="environmentSaving"
          @click="resetPublishTransport"
        >清除直发模板</el-button>
        <el-button :loading="environmentSaving" type="primary" @click="saveAccountEnvironment">保存环境</el-button>
      </template>
    </el-dialog>
  </div>
</template>

<script setup>
import {
  ref,
  reactive,
  computed,
  onMounted,
  onActivated,
  onDeactivated,
  onBeforeUnmount,
  watch,
} from 'vue'
import {
  ArrowDown,
  CircleCheckFilled,
  CircleCloseFilled,
  Loading,
  Plus,
  Refresh,
} from '@element-plus/icons-vue'
import { ElMessage, ElMessageBox } from 'element-plus'
import { useRoute, useRouter } from 'vue-router'
import { accountApi } from '@/api/account'
import { useAccountStore } from '@/stores/account'
import { waitForTask } from '@/api/task'
import { useAppStore } from '@/stores/app'
import { http } from '@/utils/request'
import { API_BASE, withToken, authHeaders } from '@/config'

const props = defineProps({
  embedded: Boolean,
  initialFilter: { type: String, default: '' }
})

const route = useRoute()
const router = useRouter()

// 获取账号状态管理
const accountStore = useAccountStore()
// 获取应用状态管理
const appStore = useAppStore()

// 平台元数据：标签页、添加账号下拉框和扫码登录共用同一份配置
const platformMeta = {
  '快手': { key: 'kuaishou', type: 4, loginKey: 'kuaishou' },
  '抖音': { key: 'douyin', type: 3, loginKey: 'douyin' },
  // 视频号的标签页 key 用 channels，但官方登录窗口只认 tencent：
  // 两个 key 分开维护，避免把 channels 传给 /interactiveLogin/start 被 400。
  '视频号': { key: 'channels', type: 2, loginKey: 'tencent' },
  '小红书': { key: 'xiaohongshu', type: 1, loginKey: 'xiaohongshu' },
  '微博': { key: 'weibo', type: 5, loginKey: 'weibo' },
  '百家号': { key: 'baijiahao', type: 6, loginKey: 'baijiahao' },
  // 2026-11-30：这些平台原来只能走旧扫码队列，现在统一进官方登录窗口
  '虎扑': { key: 'hupu', type: 7, loginKey: 'hupu' },
  'YouTube': { key: 'youtube', type: 8, loginKey: 'youtube' },
  'TikTok': { key: 'tiktok', type: 9, loginKey: 'tiktok' },
  '支付宝生活号': { key: 'alipay', type: 10, loginKey: 'alipay' }
}
const platformOptions = Object.keys(platformMeta)
// 走"官方登录窗口"的平台：把平台真实登录页拉到对话框里完成登录。
// 直接由 platformMeta.loginKey 派生，只留一份平台清单。
const INTERACTIVE_PLATFORMS = Object.fromEntries(
  Object.entries(platformMeta)
    .filter(([, meta]) => meta.loginKey)
    .map(([label, meta]) => [label, meta.loginKey])
)
// 平台键 -> 中文名，用于官方登录窗口的提示文案。
const INTERACTIVE_PLATFORM_LABELS = Object.fromEntries(
  Object.entries(INTERACTIVE_PLATFORMS).map(([label, key]) => [key, label])
)
const accountTabs = [
  { name: 'all', label: '全部' },
  ...platformOptions.map(label => ({ name: platformMeta[label].key, label }))
]

// 当前激活的标签页
const activeTab = ref('all')

// 搜索关键词
const initialAccountFilter = props.initialFilter === 'attention' ? '' : props.initialFilter
const searchKeyword = ref(initialAccountFilter)
const attentionOnly = ref(props.initialFilter === 'attention' || (props.embedded && !initialAccountFilter))

watch(() => props.initialFilter, value => {
  const keyword = value === 'attention' ? '' : value
  searchKeyword.value = keyword || ''
  attentionOnly.value = value === 'attention' || (props.embedded && !keyword)
})

// 获取账号数据（快速，不验证）
const fetchAccountsQuick = async () => {
  try {
    // 页面首次加载只读数据库健康快照，不把全部账号伪装成“验证中”。
    await accountStore.loadAccounts(true)
  } catch (error) {
    console.error('快速获取账号数据失败:', error)
  }
}

// 获取账号数据（带验证）
const fetchAccounts = async () => {
  if (appStore.isAccountRefreshing) return

  appStore.setAccountRefreshing(true)

  try {
    const res = await accountApi.checkAllAccounts()
    await waitForTask(res.data)
    // 后台任务负责回写账号健康度；页面再从 v2 账号服务读取最终状态。
    await accountStore.loadAccounts(true)
    ElMessage.success('账号校验完成')
    if (appStore.isFirstTimeAccountManagement) {
      appStore.setAccountManagementVisited()
    }
  } catch (error) {
    console.error('获取账号数据失败:', error)
    ElMessage.error('获取账号数据失败')
  } finally {
    appStore.setAccountRefreshing(false)
  }
}

// 整表校验统一走 fetchAccounts（右上角刷新按钮）：
// 后端单飞 + 30 秒缓存 + 视频号串行 + 连续两次失败才判异常。
// 页面挂载时**不再**自动触发——每打开一次页面就并发开浏览器访问视频号后台，
// 会被平台判成异常访问，把网页会话直接作废（列表一片红）。


// 页面加载时获取账号数据
onMounted(() => {
  // 只拉列表 + 健康度（纯数据库/JSON 读取，不碰平台）。
  //
  // 以前这里会顺手触发一次"整表校验"：每打开一次账号管理页，就并发开好几个
  // Chromium 去访问视频号后台。视频号对同一台机器的高频访问很敏感，会直接把
  // 网页会话判失效（表现为列表里一片红、重扫后又好了）。校验改成显式动作：
  // 点右上角刷新、或点某一行的"复检"。
  fetchAccountsQuick()
  // 会话摘要单独拉一次（一次请求拿全量），失败不影响账号列表
  accountStore.loadSessions()
  // 发布自检结论也一次拉全量：账号卡片上要显示"上次自检是否可发布"
  accountStore.loadPublishChecks()
})

// 单账号复检：走 /api/v2/accounts/<id>/check，回写状态/最后校验时间/失效原因
const checkingAccountId = ref(null)
const checkingAll = ref(false)

// 同一次扫码保存出来的多个频道共享会话：计数 >1 才提示"共用登录"
const sharedSessionGroups = computed(() => {
  const counts = {}
  for (const account of accountStore.accounts) {
    const group = account.sessionGroup
    if (!group) continue
    counts[group] = (counts[group] || 0) + 1
  }
  return Object.fromEntries(Object.entries(counts).filter(([, n]) => n > 1))
})

const isSharedSession = (row) =>
  Boolean(row?.sessionGroup && sharedSessionGroups.value[row.sessionGroup])

const CAPABILITY_LABELS = {
  login: '登录',
  publish: '发布',
  verification: '回查',
  comments: '评论',
  dm: '私信',
  identity: '身份',
}

const CAPABILITY_STATE_LABELS = {
  ready: '正常',
  blocked: '阻断',
  unknown: '未检测',
  unsupported: '未接入',
}

// 私信能力"未检测"时给一个明确的检测入口：点一下就有结论，不留"待检"这种含糊状态
const dmProbingId = ref(null)

const needsDmProbe = (row) => {
  const dm = row?.capabilities?.dm
  return Boolean(dm) && dm.state === 'unknown'
}

const handleProbeDm = async (row) => {
  if (dmProbingId.value) return
  dmProbingId.value = row.id
  try {
    const res = await accountApi.checkDmCapability(row.id)
    const data = res?.data || {}
    if (data.state === 'ready') {
      ElMessage.success(`私信可用：${data.reason || '可读取会话列表'}`)
    } else if (data.state === 'blocked') {
      ElMessage.error(`私信不可用：${data.reason || '需要重新扫码'}`)
    } else {
      ElMessage.warning(data.reason || '暂时没读出会话列表，可稍后重试')
    }
    await accountStore.loadHealth()
    accountStore.loadSessions()
  } catch (error) {
    console.error('私信能力检测失败:', error)
  } finally {
    dmProbingId.value = null
  }
}

// ---- 发布自检：登录正常 ≠ 能发布 ----
// 平台会因为实名/开通权限/绑定手机/降权把发布页关掉，而账号页仍显示"正常"。
// 自检用该账号自己的 profile 打开发布页做只读判断，结论落库并显示在这里。
const publishCheckingId = ref(null)

const PUBLISH_OUTCOME_LABELS = {
  ready: '可发布',
  ineligible: '无发布权限',
  login_required: '需重新登录',
  risk: '风控拦截',
  network: '网络异常',
  unknown: '待确认',
  probe_failed: '自检失败'
}

const publishCheckLabel = (row) => PUBLISH_OUTCOME_LABELS[row?.publishCheck?.outcome] || '未自检'

const publishCheckTagType = (row) => ({
  ready: 'success',
  ineligible: 'danger',
  login_required: 'danger',
  risk: 'warning',
  network: 'info',
  unknown: 'warning',
  probe_failed: 'info'
}[row?.publishCheck?.outcome] || 'info')

const publishCheckTooltip = (row) => {
  const check = row?.publishCheck || {}
  if (!check.outcome) {
    return '还没做过发布自检：点一下用该账号打开发布页，确认真实能否发布（只读，不会发东西）'
  }
  const when = check.checkedAt ? `（${check.checkedAt}）` : ''
  return `${publishCheckLabel(row)}${when}：${check.reason || '无说明'}`
}

const handlePublishCheck = async (row) => {
  if (publishCheckingId.value) return
  publishCheckingId.value = row.id
  try {
    const res = await accountApi.checkPublishEligibility(row.id)
    const data = res?.data || {}
    if (data.skipped) {
      ElMessage.warning(data.reason || '该账号自动动作已暂停，未打开页面')
      return
    }
    const outcome = data.outcome || ''
    if (outcome === 'ready') {
      ElMessage.success(`发布自检通过：${data.reason || '发布页可达'}`)
    } else if (outcome === 'ineligible' || outcome === 'login_required') {
      ElMessage.error(`发布自检未通过：${data.reason || outcome}`)
    } else {
      ElMessage.warning(data.reason || '自检没给出明确结论，稍后重试')
    }
    accountStore.applyPublishCheck(row.id, data)
    await accountStore.loadHealth()
  } catch (error) {
    console.error('发布自检失败:', error)
  } finally {
    publishCheckingId.value = null
  }
}

// 后端逐项判断；这里仅做展示映射，不再从“账号状态正常”推导其它能力。
const accountCapabilities = (row) => {  const capabilities = row?.capabilities || {}
  return Object.entries(CAPABILITY_LABELS).map(([key, label]) => {
    const item = capabilities[key] || {
      ok: false,
      state: 'unknown',
      reason: '后端尚未返回该能力状态',
    }
    return {
      key,
      label,
      state: item.state || (item.ok ? 'ready' : 'unknown'),
      stateLabel: CAPABILITY_STATE_LABELS[item.state] || '待检',
      reason: item.reason || '',
    }
  })
}

const attentionCapabilities = (row) => accountCapabilities(row).filter(item => item.state !== 'ready')

const accountNeedsAttention = (row) => row.status === '异常'
  || Boolean(row.automation?.paused)
  || attentionCapabilities(row).some(item => item.state === 'blocked')

const handleCheckAccount = async (row) => {
  checkingAccountId.value = row.id
  try {
    const res = await accountApi.checkAccount(row.id)
    const data = res?.data || {}
    // 后端按"连续 2 次失败才判异常"收敛，这里显示的是落库后的有效状态
    if (data.alive) {
      ElMessage.success('账号状态正常')
    } else if (data.statusText === '正常') {
      ElMessage.warning(data.reason || '本次校验未通过，暂不改变账号状态，请稍后再试')
    } else {
      ElMessage.warning(data.reason || '账号已失效，请重新登录')
    }
    await accountStore.loadHealth()
    accountStore.loadSessions()
  } catch (error) {
    console.error('账号复检失败:', error)
  } finally {
    checkingAccountId.value = null
  }
}

// ---------------- 会话保活（登录窗口剩余天数 / 立即续期）----------------
//
// 语义提醒：抖音的 60 天窗口由 sid_guard 决定，普通网页访问**不会**延长它。
// 所以这里显示"还剩几天 + 上次触达刷到了什么"，而不是"%已自动续期"。
// 「立即续期」= 让后端立刻像官方网页一样访问一次（刷新设备票、更新证据）。

const SESSION_OUTCOME_LABELS = {
  renewed: '会话已重签',
  device_refreshed: '设备票已刷新',
  unchanged: '页面正常但无变化',
  checked_only: '仅做了存活校验',
  expired: '登录已失效',
  risk: '遇到安全验证',
  network: '网络失败',
  page_changed: '页面可能改版',
  probe_failed: '探针异常',
  window_warning: '窗口预警',
  deferred: '本轮已延后'
}

const shortTime = (value) => String(value || '').slice(5, 16)

const touchingAccountId = ref(null)

const sessionDaysText = (row) => {
  const days = row?.session?.daysLeft
  if (days === null || days === undefined || Number.isNaN(Number(days))) return '窗口未知'
  const value = Number(days)
  if (value <= 0) return '窗口已到期'
  return `剩余 ${value >= 10 ? Math.round(value) : value.toFixed(1)} 天`
}

const sessionDaysClass = (row) => {
  const days = row?.session?.daysLeft
  if (days === null || days === undefined) return 'is-muted'
  const value = Number(days)
  const warnDays = Number(accountStore.keeper?.warnDays || 30)
  if (value <= 7) return 'is-danger'
  if (value <= warnDays) return 'is-warning'
  return 'is-ok'
}

const sessionOutcomeText = (row) => {
  const outcome = row?.session?.lastOutcome
  if (!outcome) return '尚未触达'
  return SESSION_OUTCOME_LABELS[outcome] || outcome
}

const accountIssueText = (row) => {
  if (row?.errorKind === 'credential_undecryptable') {
    return '登录凭据无法读取，请重新登录该账号'
  }
  return String(row?.failReason || '').trim()
}

const sessionTooltip = (row) => {
  const session = row?.session || {}
  const parts = []
  if (session.sessionIssuedAt) parts.push(`签发 ${session.sessionIssuedAt}`)
  if (session.sessionExpiresAt) parts.push(`到期 ${session.sessionExpiresAt}`)
  if (session.nextDueAt) parts.push(`下次触达 ${session.nextDueAt}`)
  if (session.warningAt) parts.push(`已预警 ${session.warningAt}`)
  parts.push(`30 天内设备票刷新 ${session.deviceRefreshed30d || 0} 次`)
  parts.push('窗口到期只能重新扫码，任何访问都无法延长它')
  return parts.join('；')
}

const handleTouchSession = async (row) => {
  if (touchingAccountId.value) return
  touchingAccountId.value = row.id
  try {
    const res = await accountApi.touchAccountSession(row.id)
    const data = res?.data || {}
    const outcome = data.outcome || ''
    if (data.skipped) {
      ElMessage.warning(data.reason || '该账号自动动作已暂停，未触达平台')
    } else if (outcome === 'expired') {
      ElMessage.error('保活触达返回登录失效，请重新扫码登录')
    } else if (outcome === 'risk') {
      ElMessage.warning('触达遇到安全验证，已自动降速，稍后再试')
    } else if (outcome === 'network' || outcome === 'probe_failed') {
      ElMessage.warning(data.error || '触达没成功，账号状态未改变')
    } else if (data.licenseLeft !== undefined && data.licenseLeft !== null) {
      ElMessage.success(`触达完成：${SESSION_OUTCOME_LABELS[outcome] || outcome}，窗口剩余 ${Number(data.licenseLeft).toFixed(1)} 天`)
    } else {
      ElMessage.success(`触达完成：${SESSION_OUTCOME_LABELS[outcome] || outcome || '已刷新'}`)
    }
    await Promise.all([accountStore.loadSessions(), accountStore.loadHealth()])
  } catch (error) {
    console.error('保活触达失败:', error)
  } finally {
    touchingAccountId.value = null
  }
}

// 判断状态是否可点击（异常状态可点击）
const isStatusClickable = (status) => {  return status === '异常'; // 只有异常状态可点击，验证中不可点击
}

const statusClass = (status) => {
  if (status === '正常') return 'is-good'
  if (status === '验证中') return 'is-pending'
  return 'is-danger'
}

// 处理状态点击事件
const handleStatusClick = (row) => {
  if (isStatusClickable(row.status)) {
    // 触发重新登录流程
    handleReLogin(row)
  }
}

// 过滤后的账号列表
const filteredAccounts = computed(() => {
  const keyword = searchKeyword.value.trim()
  return accountStore.accounts
    .filter(account => !keyword || account.name.includes(keyword))
    .filter(account => !attentionOnly.value || accountNeedsAttention(account))
    .sort((left, right) => Number(accountNeedsAttention(right)) - Number(accountNeedsAttention(left)))
})

// 当前标签页对应的账号列表
const activeAccounts = computed(() => {
  const tab = accountTabs.find(item => item.name === activeTab.value)
  if (!tab || tab.name === 'all') return filteredAccounts.value
  return filteredAccounts.value.filter(account => account.platform === tab.label)
})

// 是否正在筛选（搜索词或"只看异常"）。
// 从「今天」页点某个账号卡片跳过来时会带 ``?filter=账号名``，搜索框会被预填，
// 列表只剩一条——用户很容易误以为"账号丢了"。这里显式提示并给一键清除。
const filterActive = computed(
  () => Boolean(String(searchKeyword.value || '').trim()) || attentionOnly.value
)

const totalAccountCount = computed(() => accountStore.accounts.length)

function clearAccountFilters() {
  searchKeyword.value = ''
  attentionOnly.value = false
  if (String(route.query.filter || '').trim()) {
    const query = { ...route.query }
    delete query.filter
    router.replace({ path: route.path, query })
  }
}

const tabEmptyText = computed(() => {
  if (attentionOnly.value && !searchKeyword.value) return '账号状态正常'
  const tab = accountTabs.find(item => item.name === activeTab.value)
  return !tab || tab.name === 'all' ? '暂无账号数据' : `暂无${tab.label}账号数据`
})

// 对话框相关
const dialogVisible = ref(false)
const dialogType = ref('add') // 'add' 或 'edit'
const reLoginMode = ref(false)
const accountFormRef = ref(null)

// 账号表单
const accountForm = reactive({
  id: null,
  name: '',
  platform: '',
  status: '正常'
})

const environmentVisible = ref(false)
const environmentAccount = ref(null)
const environmentLoading = ref(false)
const environmentSaving = ref(false)
const environmentForm = reactive({
  profileExists: false,
  proxyServer: '',
  proxyUsername: '',
  proxyPassword: '',
})
const transportRows = ref([])
const egressVerifying = ref(false)
const egressForm = reactive({
  ip: '',
  httpIp: '',
  browserIp: '',
  match: false,
  error: '',
  httpError: '',
  browserError: '',
})

const transportHasTemplate = computed(() =>
  transportRows.value.some((item) => item.templateReady)
)

const TRANSPORT_PLATFORM_NAMES = {
  1: '小红书',
  2: '视频号',
  3: '抖音',
}

const transportPlatformName = (platformType) =>
  TRANSPORT_PLATFORM_NAMES[platformType] || `平台 ${platformType}`

// 表单验证规则
const rules = {
  platform: [{ required: true, message: '请选择平台', trigger: 'change' }],
  name: []
}

// SSE连接状态
const sseConnecting = ref(false)
const qrCodeData = ref('')
const loginStatus = ref('')
const needSecondVerify = ref(false)
const verifyStage = ref('phone')
const verifyPhone = ref('')
const verifyCode = ref('')
const verifySubmitting = ref(false)
const verifySubmitted = ref(false)
const verifyCooldown = ref(0)
const loginMethod = ref('qr')
const loginPhone = ref('')
const loginPassword = ref('')
const loginErrorMessage = ref('')
const loginProgressText = ref('')
const directSmsFlow = ref(false)
const currentLoginId = ref('')
const currentPlatform = ref('')
const currentAccountName = ref('')
const currentAccountId = ref(null)
// 「登录到」：新建账号 or 覆盖已有账号（覆盖时复用该账号 id，只换 Cookie）
const loginTarget = ref('new')
const slotAccounts = ref([])
const slotLoading = ref(false)
const selectedSlotId = ref(null)
// 当前走"官方登录窗口"的平台 key（douyin / xiaohongshu / tencent）
const currentInteractivePlatform = ref('douyin')
let verifyCooldownTimer = null
const interactiveLoginActive = ref(false)
const interactiveLoginStarting = ref(false)
const interactiveLoginStatus = ref('')
// 远程窗口需要保持画面/输入透传的三种状态：
//   starting / running —— 正常登录中
//   collecting         —— 视频号"一次扫码、多频道保存"阶段：窗口必须继续可操作
const interactiveBrowserLive = computed(() =>
  ['starting', 'running', 'collecting'].includes(interactiveLoginStatus.value)
)

// 当前平台的保活口径：多久触达一次 / 窗口最长多久 / 多少天开始预警。
// 数字来自后端 /api/v2/keeper/status 的 platformKeepalive，不在前端写死。
const currentKeepalive = computed(() => {
  const label = interactiveLoginPlatform.value
  const rows = accountStore.keeper?.platformKeepalive || []
  const row = rows.find(item => item.label === label) || {}
  const hours = Number(row.touchHours || 0)
  const maxDays = Number(row.maxWindowDays)
  const warnDays = Number(row.warnDays || accountStore.keeper?.warnDays || 30)
  const windowText = Number.isFinite(maxDays) && maxDays > 0
    ? `上限约 ${maxDays} 天（${row.windowSource || '平台固定窗口'}）`
    : '按平台会话有效期自动换算'
  return {
    touchHours: hours > 0 ? hours : '—',
    windowText,
    warnDays
  }
})
const interactiveLoginMessage = ref('')
const interactiveLoginId = ref('')
const interactiveLoginPlatform = ref('')
const interactiveSavedCount = ref(0)
const interactiveFrameUrl = ref('')
const interactiveImageRef = ref(null)
const remoteInputText = ref('')
const remotePointerDown = ref(false)
const INTERACTIVE_POLL_INTERVAL_MS = 1000
const INTERACTIVE_REQUEST_TIMEOUT_MS = 8000
let interactivePollTimer = null
let interactiveActionRefreshTimer = null
let interactiveCompletionTimer = null
// 「已经处理过成功」的独立标记。
// 不能用 interactiveLoginStatus === 'success' 当判据：轮询会先把 status 写成
// success 再调用 completeInteractiveLogin，那个判据会让关闭逻辑直接 return，
// 结果就是"提示成功但窗口不关"。
let interactiveLoginCompleted = false
let interactivePollGeneration = 0
let interactiveFrameLoading = false
let interactiveFrameObjectUrl = ''
let interactiveFrameVersion = -1
let interactiveFrameController = null
let interactiveStatusController = null
let interactiveStatusLoading = false
let accountPageActive = false
let remoteLastMoveAt = 0
const remoteZoom = ref(1)
const qrZoom = ref(1)
const REMOTE_ZOOM_MIN = 0.5
const REMOTE_ZOOM_MAX = 3
const QR_ZOOM_MIN = 1
const QR_ZOOM_MAX = 4

const clampZoom = (value, min, max) => Math.min(max, Math.max(min, Math.round(value * 100) / 100))

const remoteStageStyle = computed(() =>
  remoteZoom.value > 1 ? { overflow: 'auto' } : {}
)

const remoteImageStyle = computed(() => {
  if (remoteZoom.value <= 1) return {}
  return {
    width: `${remoteZoom.value * 100}%`,
    maxHeight: 'none',
  }
})

const qrImageStyle = computed(() => ({
  width: `${200 * qrZoom.value}px`,
  maxWidth: 'none',
  maxHeight: 'none',
}))

const zoomRemoteIn = () => { remoteZoom.value = clampZoom(remoteZoom.value + 0.25, REMOTE_ZOOM_MIN, REMOTE_ZOOM_MAX) }
const zoomRemoteOut = () => { remoteZoom.value = clampZoom(remoteZoom.value - 0.25, REMOTE_ZOOM_MIN, REMOTE_ZOOM_MAX) }
const resetRemoteZoom = () => { remoteZoom.value = 1 }
const zoomQrIn = () => { qrZoom.value = clampZoom(qrZoom.value + 0.5, QR_ZOOM_MIN, QR_ZOOM_MAX) }
const zoomQrOut = () => { qrZoom.value = clampZoom(qrZoom.value - 0.5, QR_ZOOM_MIN, QR_ZOOM_MAX) }
const resetQrZoom = () => { qrZoom.value = 1 }

const clearVerifyCooldown = () => {
  if (verifyCooldownTimer) {
    clearInterval(verifyCooldownTimer)
    verifyCooldownTimer = null
  }
  verifyCooldown.value = 0
}

const startVerifyCooldown = (seconds = 60) => {
  clearVerifyCooldown()
  verifyCooldown.value = seconds
  verifyCooldownTimer = setInterval(() => {
    verifyCooldown.value = Math.max(0, verifyCooldown.value - 1)
    if (verifyCooldown.value === 0) {
      clearVerifyCooldown()
    }
  }, 1000)
}

const loginPlatformKey = (platform) => INTERACTIVE_PLATFORMS[platform] || ''

// 登录账号选择：拉取该平台已有账号，供「覆盖已有账号」下拉使用。
const loadAccountSlots = async (platform) => {
  const key = loginPlatformKey(platform)
  slotAccounts.value = []
  selectedSlotId.value = null
  loginTarget.value = 'new'
  if (!key) return
  slotLoading.value = true
  try {
    const res = await http.get('/accounts/slots', { platform: key }, { silent: true })
    const data = res?.data || {}
    slotAccounts.value = Array.isArray(data.accounts) ? data.accounts : []
  } catch (error) {
    console.warn('读取账号槽位失败:', error)
    slotAccounts.value = []
  } finally {
    slotLoading.value = false
  }
}

const handleLoginTargetChange = (value) => {
  if (value !== 'existing') {
    // 切回新建：清掉覆盖时带出的账号 id；若名称是覆盖时自动带出的，也一并清掉
    currentAccountId.value = null
    if (slotAccounts.value.some(slot => slot.name === accountForm.name)) {
      accountForm.name = ''
    }
    selectedSlotId.value = null
    return
  }
  if (!slotAccounts.value.length) {
    loginTarget.value = 'new'
    ElMessage.info('该平台还没有可覆盖的账号，请先新建')
    return
  }
  if (!selectedSlotId.value) selectedSlotId.value = slotAccounts.value[0].id
  handleSlotChange(selectedSlotId.value)
}

const handleSlotChange = (slotId) => {
  const slot = slotAccounts.value.find(item => item.id === slotId)
  if (!slot) return
  currentAccountId.value = slot.id
  accountForm.name = slot.name
}

const handleLoginPlatformChange = (platform) => {
  if (platform !== '抖音') {
    loginMethod.value = 'qr'
    loginPhone.value = ''
    loginPassword.value = ''
  }
  // 换平台必须重拉槽位，否则会把上一个平台的账号覆盖掉
  loadAccountSlots(platform)
}

// 添加账号
const handleAddAccount = () => {
  resetInteractiveLogin()
  const currentTab = accountTabs.find(item => item.name === activeTab.value)
  const defaultPlatform = currentTab && currentTab.name !== 'all' ? currentTab.label : ''
  dialogType.value = 'add'
  reLoginMode.value = false
  Object.assign(accountForm, {
    id: null,
    name: '',
    platform: defaultPlatform,
    status: '正常'
  })
  // 重置SSE状态
  sseConnecting.value = false
  qrCodeData.value = ''
  loginStatus.value = ''
  needSecondVerify.value = false
  verifyStage.value = 'phone'
  verifyPhone.value = ''
  verifyCode.value = ''
  verifySubmitting.value = false
  verifySubmitted.value = false
  clearVerifyCooldown()
  loginMethod.value = 'qr'
  loginPhone.value = ''
  loginPassword.value = ''
  loginErrorMessage.value = ''
  directSmsFlow.value = false
  currentLoginId.value = ''
  // 登录账号选择：重置为「新建账号」，并按当前平台预载可覆盖的账号
  loginTarget.value = 'new'
  slotAccounts.value = []
  selectedSlotId.value = null
  slotLoading.value = false
  dialogVisible.value = true
  if (accountForm.platform) loadAccountSlots(accountForm.platform)
}

// 编辑账号
const handleEdit = (row) => {
  dialogType.value = 'edit'
  reLoginMode.value = false
  Object.assign(accountForm, {
    id: row.id,
    name: row.name,
    platform: row.platform,
    status: row.status
  })
  dialogVisible.value = true
}

const openAccountEnvironment = async (row) => {
  environmentAccount.value = row
  environmentVisible.value = true
  environmentLoading.value = true
  Object.assign(environmentForm, {
    profileExists: Boolean(row.environment?.profileExists),
    proxyServer: row.environment?.proxyServer || '',
    proxyUsername: row.environment?.proxyUsername || '',
    proxyPassword: '',
  })
  try {
    const res = await accountApi.getAccountEnvironment(row.id)
    const data = res?.data || {}
    Object.assign(environmentForm, {
      profileExists: Boolean(data.profileExists),
      proxyServer: data.proxyServer || '',
      proxyUsername: data.proxyUsername || '',
      proxyPassword: '',
    })
  } catch (error) {
    console.error('读取账号环境失败:', error)
  } finally {
    environmentLoading.value = false
  }
  await loadPublishTransport(row.id)
  await loadProxyEgress(row.id)
}

const loadPublishTransport = async (accountId) => {
  try {
    const res = await accountApi.getPublishTransport(accountId)
    transportRows.value = Array.isArray(res?.data) ? res.data : []
  } catch (error) {
    console.error('读取发布通道状态失败:', error)
    transportRows.value = []
  }
}

const loadProxyEgress = async (accountId) => {
  try {
    const res = await accountApi.getProxyEgress(accountId)
    const data = res?.data || {}
    egressForm.ip = data.ip || ''
    egressForm.httpIp = data.httpIp || ''
    egressForm.browserIp = data.browserIp || ''
    egressForm.match = Boolean(data.match)
    egressForm.error = data.error || ''
    egressForm.httpError = data.httpError || ''
    egressForm.browserError = data.browserError || ''
  } catch (error) {
    egressForm.ip = ''
    egressForm.httpIp = ''
    egressForm.browserIp = ''
    egressForm.match = false
    egressForm.error = ''
    egressForm.httpError = ''
    egressForm.browserError = ''
  }
}

const verifyProxyEgress = async () => {
  if (!environmentAccount.value || egressVerifying.value) return
  egressVerifying.value = true
  try {
    const res = await accountApi.verifyProxyEgress(environmentAccount.value.id)
    const data = res?.data || {}
    egressForm.ip = data.ip || ''
    egressForm.httpIp = data.httpIp || ''
    egressForm.browserIp = data.browserIp || ''
    egressForm.match = Boolean(data.match)
    egressForm.error = data.error || ''
    egressForm.httpError = data.httpError || ''
    egressForm.browserError = data.browserError || ''
    if (data.match) {
      ElMessage.success('HTTP 与浏览器使用同一出口：' + data.httpIp)
    } else if (data.httpIp && data.browserIp) {
      ElMessage.warning(`出口不一致：HTTP ${data.httpIp} / 浏览器 ${data.browserIp}`)
    } else {
      ElMessage.warning(data.error || '未能完成双出口验证')
    }
  } catch (error) {
    ElMessage.error(error?.message || '验证出口失败')
  } finally {
    egressVerifying.value = false
  }
}

const checkAllAccounts = async () => {
  if (checkingAll.value) return
  checkingAll.value = true
  try {
    const res = await accountApi.checkAllAccounts()
    const data = res?.data || {}
    ElMessage.success('批量检查完成：正常 ' + (data.ok || 0) + ' / 异常 ' + (data.bad || 0))
    await accountStore.loadHealth()
    await fetchAccountsQuick()
  } catch (error) {
    ElMessage.error(error?.message || '批量检查失败')
  } finally {
    checkingAll.value = false
  }
}

const resetPublishTransport = async () => {
  if (!environmentAccount.value) return
  environmentSaving.value = true
  try {
    await accountApi.clearPublishTransport(environmentAccount.value.id)
    ElMessage.success('已清除直发模板，下次发布会重新录制')
    await loadPublishTransport(environmentAccount.value.id)
  } catch (error) {
    ElMessage.error('清除直发模板失败')
  } finally {
    environmentSaving.value = false
  }
}

const saveAccountEnvironment = async () => {
  if (!environmentAccount.value || environmentSaving.value) return
  environmentSaving.value = true
  try {
    const proxy = {
      server: environmentForm.proxyServer.trim(),
      username: environmentForm.proxyUsername.trim(),
    }
    if (environmentForm.proxyPassword) proxy.password = environmentForm.proxyPassword
    const res = await accountApi.updateAccountEnvironment(environmentAccount.value.id, proxy)
    Object.assign(environmentForm, res?.data || {})
    environmentForm.proxyPassword = ''
    environmentVisible.value = false
    ElMessage.success('账号运行环境已保存，下次登录或发布时生效')
    await fetchAccountsQuick()
  } catch (error) {
    ElMessage.error(error?.message || '保存账号环境失败')
  } finally {
    environmentSaving.value = false
  }
}

// 删除账号
const deletePendingId = ref(null)

const handleDelete = async (row) => {
  if (deletePendingId.value !== null) return
  try {
    await ElMessageBox.confirm(
      `确定要删除账号 ${row.name} 吗？`,
      '警告',
      {
        confirmButtonText: '确定',
        cancelButtonText: '取消',
        type: 'warning',
      }
    )
  } catch (e) {
    return // 用户取消
  }

  deletePendingId.value = row.id
  try {
    // 调用API删除账号
    const response = await accountApi.deleteAccount(row.id)
    if (response?.code === 200) {
      // 从状态管理中删除账号
      accountStore.deleteAccount(row.id)
      ElMessage({ type: 'success', message: '删除成功' })
    } else {
      ElMessage.error(response?.msg || '删除失败')
    }
  } catch (error) {
    // request 拦截器已统一提示后端/网络错误，这里只留日志，避免重复弹窗
    console.error('删除账号失败:', error)
  } finally {
    deletePendingId.value = null
  }
}

const handleAutomationCommand = async (row) => {
  if (row.automation?.paused) {
    try {
      await ElMessageBox.confirm(
        `恢复 ${row.name} 的自动发布、私信、评论与巡检？请先确认平台侧限制已经解除。`,
        '恢复自动动作',
        { confirmButtonText: '确认恢复', cancelButtonText: '取消', type: 'warning' }
      )
    } catch (error) {
      return
    }
    try {
      await accountApi.resumeAutomation(row.id)
      ElMessage.success('自动动作已恢复')
    } catch (error) {
      return
    }
  } else {
    let reason = ''
    try {
      const result = await ElMessageBox.prompt(
        '暂停后，发布、私信、评论、巡检和数据回流都不会访问该平台账号。留空原因将长期暂停，直到手动恢复。',
        '暂停自动动作',
        {
          confirmButtonText: '确认暂停',
          cancelButtonText: '取消',
          inputPlaceholder: '例如：平台收到账号限制通知，等待人工复核',
          inputValidator: value => String(value || '').length <= 300,
        }
      )
      reason = String(result.value || '').trim()
    } catch (error) {
      return
    }
    try {
      await accountApi.pauseAutomation(row.id, reason || '人工暂停，等待复核')
      ElMessage.success('自动动作已暂停')
    } catch (error) {
      return
    }
  }
  await accountStore.loadAccounts(true)
}

// 下载Cookie文件
const handleDownloadCookie = (row) => {
  // 从后端获取Cookie文件
  const baseUrl = API_BASE
  const downloadUrl = withToken(`${baseUrl}/downloadCookie?filePath=${encodeURIComponent(row.filePath)}`)

  // 创建一个隐藏的链接来触发下载
  const link = document.createElement('a')
  link.href = downloadUrl
  link.download = `${row.name}_cookie.json`
  link.target = '_blank'
  link.style.display = 'none'
  document.body.appendChild(link)
  link.click()
  document.body.removeChild(link)
}

// 上传Cookie文件
const handleUploadCookie = (row) => {
  // 创建一个隐藏的文件输入框
  const input = document.createElement('input')
  input.type = 'file'
  input.accept = '.json'
  input.style.display = 'none'
  document.body.appendChild(input)

  input.onchange = async (event) => {
    const file = event.target.files[0]
    if (!file) return

    // 检查文件类型
    if (!file.name.endsWith('.json')) {
      ElMessage.error('请选择JSON格式的Cookie文件')
      document.body.removeChild(input)
      return
    }

    try {
      // 创建FormData对象
      const formData = new FormData()
      formData.append('file', file)
      formData.append('id', row.id)
      formData.append('platform', row.platform)

      // 使用统一的http封装发送上传请求
      await http.upload('/uploadCookie', formData)

      ElMessage.success('Cookie文件上传成功')
      // 刷新账号列表以显示更新
      fetchAccounts()
    } catch (error) {
      ElMessage.error('Cookie文件上传失败')
    } finally {
      document.body.removeChild(input)
    }
  }

  input.click()
}

// 重新登录账号
const handleReLogin = (row) => {
  resetInteractiveLogin()
  // 设置表单信息
  dialogType.value = 'edit'
  reLoginMode.value = true
  Object.assign(accountForm, {
    id: row.id,
    name: row.name,
    platform: row.platform,
    status: row.status
  })

  // 重置SSE状态
  sseConnecting.value = false
  qrCodeData.value = ''
  loginStatus.value = ''
  needSecondVerify.value = false
  verifyStage.value = 'phone'
  verifyPhone.value = ''
  verifyCode.value = ''
  verifySubmitting.value = false
  verifySubmitted.value = false
  clearVerifyCooldown()
  loginMethod.value = 'qr'
  loginPhone.value = ''
  loginPassword.value = ''
  loginErrorMessage.value = ''
  directSmsFlow.value = false
  currentLoginId.value = ''

  // 显示对话框，由用户选择扫码、验证码或密码登录
  dialogVisible.value = true
}

// 头像直接在本地渲染首字。以前每行都请求 ui-avatars.com，账号一多就会同时
// 产生大量跨域图片请求和图片解码任务，离线和内网环境下还会一直占着连接。
const avatarText = (name) => Array.from(String(name || '账').trim())[0]?.toUpperCase() || '账'

// SSE事件源对象
let eventSource = null

// 关闭SSE连接
const closeSSEConnection = () => {
  if (eventSource) {
    eventSource.close()
    eventSource = null
  }
}

const cancelLogin = () => {
  closeInteractiveLogin()
  closeSSEConnection()
  sseConnecting.value = false
  qrCodeData.value = ''
  loginStatus.value = ''
  needSecondVerify.value = false
  verifyStage.value = 'phone'
  verifyPhone.value = ''
  verifyCode.value = ''
  verifySubmitting.value = false
  verifySubmitted.value = false
  clearVerifyCooldown()
  loginMethod.value = 'qr'
  loginPhone.value = ''
  loginPassword.value = ''
  loginErrorMessage.value = ''
  directSmsFlow.value = false
  currentLoginId.value = ''
  reLoginMode.value = false
  dialogVisible.value = false
}

const clearInteractiveTimers = ({ abort = true } = {}) => {
  interactivePollGeneration += 1
  if (interactivePollTimer) {
    clearTimeout(interactivePollTimer)
    interactivePollTimer = null
  }
  if (interactiveActionRefreshTimer) {
    clearTimeout(interactiveActionRefreshTimer)
    interactiveActionRefreshTimer = null
  }
  if (abort) {
    interactiveFrameController?.abort()
    interactiveStatusController?.abort()
  }
  interactiveFrameController = null
  interactiveStatusController = null
}

const releaseInteractiveFrame = () => {
  if (interactiveFrameObjectUrl) {
    URL.revokeObjectURL(interactiveFrameObjectUrl)
    interactiveFrameObjectUrl = ''
  }
  interactiveFrameUrl.value = ''
  interactiveFrameVersion = -1
}

const resetInteractiveLogin = () => {
  clearInteractiveTimers()
  releaseInteractiveFrame()
  interactiveLoginActive.value = false
  interactiveLoginStarting.value = false
  interactiveLoginStatus.value = ''
  interactiveLoginMessage.value = ''
  interactiveLoginId.value = ''
  interactiveLoginPlatform.value = ''
  interactiveSavedCount.value = 0
  interactiveLoginCompleted = false
  remoteInputText.value = ''
  remotePointerDown.value = false
  interactiveFrameLoading = false
}

const closeInteractiveLogin = (notifyServer = true) => {
  const sessionId = interactiveLoginId.value
  clearInteractiveTimers()
  releaseInteractiveFrame()
  if (notifyServer && sessionId && interactiveLoginStatus.value !== 'success') {
    http.post('/interactiveLogin/stop', { id: sessionId }, { silent: true }).catch(() => {})
  }
  resetInteractiveLogin()
}

const interactivePollingAllowed = () => (
  accountPageActive
  && !document.hidden
  && Boolean(interactiveLoginId.value)
  && interactiveBrowserLive.value
)

const refreshInteractiveFrame = async ({ force = false, version = null } = {}) => {
  const sessionId = interactiveLoginId.value
  if (!sessionId || interactiveFrameLoading || !accountPageActive || document.hidden) return false
  // collecting 阶段也要继续拉帧：用户需要在窗口里点频道切换
  if (!interactiveBrowserLive.value) return false
  if (!force && Number.isFinite(version) && version === interactiveFrameVersion) return false
  interactiveFrameLoading = true
  const controller = new AbortController()
  interactiveFrameController = controller
  const timeout = window.setTimeout(() => controller.abort(), INTERACTIVE_REQUEST_TIMEOUT_MS)
  try {
    const response = await fetch(
      `${API_BASE}/interactiveLogin/frame?id=${encodeURIComponent(sessionId)}&t=${Date.now()}`,
      { headers: authHeaders(), cache: 'no-store', signal: controller.signal }
    )
    if (response.ok && response.status === 200) {
      const blob = await response.blob()
      if (blob.size > 0) {
        const nextUrl = URL.createObjectURL(blob)
        if (
          controller.signal.aborted
          || !accountPageActive
          || document.hidden
          || interactiveLoginId.value !== sessionId
        ) {
          URL.revokeObjectURL(nextUrl)
          return false
        }
        if (interactiveFrameObjectUrl) URL.revokeObjectURL(interactiveFrameObjectUrl)
        interactiveFrameObjectUrl = nextUrl
        interactiveFrameUrl.value = nextUrl
        if (Number.isFinite(version)) interactiveFrameVersion = version
        return true
      }
    }
  } catch (error) {
    // A later poll will recover from a transient frame timeout.
  } finally {
    window.clearTimeout(timeout)
    if (interactiveFrameController === controller) interactiveFrameController = null
    interactiveFrameLoading = false
  }
  return false
}

const completeInteractiveLogin = () => {
  if (interactiveLoginCompleted) return
  interactiveLoginCompleted = true
  interactiveLoginStatus.value = 'success'
  interactiveLoginMessage.value = interactiveLoginMessage.value || '登录成功，账号和 Cookie 已保存'
  clearInteractiveTimers({ abort: false })
  interactiveCompletionTimer = window.setTimeout(async () => {
    interactiveCompletionTimer = null
    // 页面被切走也要关：对话框属于本组件，留着只会让用户回来时看到
    // "成功但不关"的僵尸状态（以前就是这个表现）。
    dialogVisible.value = false
    interactiveLoginActive.value = false
    reLoginMode.value = false
    await fetchAccounts()
    ElMessage.success(dialogType.value === 'edit' ? '重新登录成功' : '账号添加成功')
  }, 900)
}

// 视频号"一次扫码、多频道保存"的收尾动作：用户在窗口里切完所有频道后点「完成并关闭」
const finishInteractiveLogin = async () => {
  const saved = interactiveSavedCount.value
  const sessionId = interactiveLoginId.value
  if (sessionId) {
    await http.post('/interactiveLogin/stop', { id: sessionId }, { silent: true }).catch(() => {})
  }
  clearInteractiveTimers()
  releaseInteractiveFrame()
  resetInteractiveLogin()
  dialogVisible.value = false
  interactiveLoginActive.value = false
  reLoginMode.value = false
  await fetchAccountsQuick()
  await accountStore.loadHealth()
  if (saved > 0) {
    ElMessage.success(`已保存 ${saved} 个视频号频道，共用一个登录会话`)
  }
}

const pollInteractiveLogin = async () => {
  const sessionId = interactiveLoginId.value
  if (!sessionId || interactiveStatusLoading || !interactivePollingAllowed()) return
  interactiveStatusLoading = true
  const controller = new AbortController()
  interactiveStatusController = controller
  const timeout = window.setTimeout(() => controller.abort(), INTERACTIVE_REQUEST_TIMEOUT_MS)
  try {
    const response = await http.get(
      '/interactiveLogin/status',
      { id: sessionId },
      {
        silent: true,
        signal: controller.signal,
        timeout: INTERACTIVE_REQUEST_TIMEOUT_MS,
      }
    )
    if (
      controller.signal.aborted
      || !accountPageActive
      || document.hidden
      || interactiveLoginId.value !== sessionId
    ) return
    const data = response.data || {}
    interactiveLoginMessage.value = data.message || interactiveLoginMessage.value
    if (Number.isFinite(Number(data.saved_count))) {
      const saved = Number(data.saved_count)
      // 每保存一个频道就静默刷新一次列表，用户能立刻看到新增的账号
      if (saved > interactiveSavedCount.value) {
        interactiveSavedCount.value = saved
        fetchAccountsQuick()
        accountStore.loadHealth()
      }
    }
    // 成功必须先处理：completeInteractiveLogin 负责"关窗口 + 关对话框"，
    // 放在 status 赋值之后就永远进不去（判据会以为已经处理过）。
    if (data.status === 'success') {
      completeInteractiveLogin()
      return
    }
    const version = Number(data.version)
    const nextStatus = data.status || interactiveLoginStatus.value
    interactiveLoginStatus.value = nextStatus
    // 后端每推一个新帧才递增 version。只有在画面真的变化时才下载图片，
    // 不再按固定 220ms 重复下载完全相同的一帧。
    if (
      ['starting', 'running', 'collecting'].includes(nextStatus)
      && Number.isFinite(version)
      && version !== interactiveFrameVersion
    ) {
      await refreshInteractiveFrame({ version })
    }
    if (data.status === 'collecting') {
      // 视频号"一次扫码、多频道保存"：窗口保持打开，等用户切换频道继续保存，
      // 或点「完成并关闭」。绝不能在这里关窗——关掉就等于开一次新会话，
      // 会把刚保存的会话挤下线。
      return
    }
    if (data.status === 'failed' || data.status === 'expired') {
      clearInteractiveTimers()
      interactiveLoginMessage.value = data.message || '官方登录窗口异常退出'
      ElMessage.error(interactiveLoginMessage.value)
      interactiveLoginStatus.value = data.status
    } else {
      interactiveLoginStatus.value = data.status || interactiveLoginStatus.value
    }
  } catch (error) {
    if (!controller.signal.aborted && error?.response?.status === 404) {
      clearInteractiveTimers()
      interactiveLoginStatus.value = 'failed'
      interactiveLoginMessage.value = '登录窗口已关闭，请重新打开'
    }
  } finally {
    window.clearTimeout(timeout)
    if (interactiveStatusController === controller) interactiveStatusController = null
    interactiveStatusLoading = false
  }
}

const scheduleInteractivePoll = (delay = INTERACTIVE_POLL_INTERVAL_MS) => {
  if (interactivePollTimer) clearTimeout(interactivePollTimer)
  if (!interactivePollingAllowed()) {
    interactivePollTimer = null
    return
  }
  const generation = interactivePollGeneration
  interactivePollTimer = window.setTimeout(async () => {
    interactivePollTimer = null
    if (generation !== interactivePollGeneration || !interactivePollingAllowed()) return
    await pollInteractiveLogin()
    if (generation === interactivePollGeneration && interactivePollingAllowed()) {
      scheduleInteractivePoll()
    }
  }, Math.max(0, delay))
}

const startInteractivePolling = () => {
  clearInteractiveTimers()
  if (interactivePollingAllowed()) scheduleInteractivePoll(0)
}

const startInteractiveLogin = async (name, accountId = null, platform = 'douyin', options = {}) => {
  closeInteractiveLogin()
  remoteZoom.value = 1
  const platformLabel = INTERACTIVE_PLATFORM_LABELS[platform] || '抖音'
  const seeded = Boolean(options.seedAccountId)
  interactiveLoginActive.value = true
  interactiveLoginStarting.value = true
  interactiveLoginStatus.value = 'starting'
  interactiveLoginMessage.value = seeded
    ? '正在用现有登录会话打开频道列表…'
    : `正在打开${platformLabel}官方登录窗口`
  interactiveLoginPlatform.value = platformLabel
  interactiveSavedCount.value = 0
  interactiveLoginCompleted = false
  currentAccountName.value = name
  currentAccountId.value = accountId
  try {
    const response = await http.post('/interactiveLogin/start', {
      id: name,
      account_id: accountId,
      platform,
      seed_account_id: options.seedAccountId || null
    })
    const data = response.data || {}
    interactiveLoginId.value = data.session || ''
    interactiveLoginStatus.value = data.status || 'running'
    interactiveLoginMessage.value = data.message || `请在${platformLabel}官方窗口完成登录`
    interactiveFrameVersion = -1
    // 状态请求负责发现新帧；每次请求完成后才安排下一次，网络变慢时不会叠加。
    startInteractivePolling()
  } catch (error) {
    interactiveLoginStatus.value = 'failed'
    interactiveLoginMessage.value = error?.message || `打开${platformLabel}官方登录窗口失败`
  } finally {
    interactiveLoginStarting.value = false
  }
}

// 视频号：用该账号现有会话打开频道列表，把同一微信下其它频道补登进来。
// 不重新扫码 → 不产生新会话，所以不会把现有账号顶下线。
const handleSeedChannels = (row) => {
  if (!row?.id) return
  startInteractiveLogin(row.name || '补登频道', null, 'tencent', { seedAccountId: row.id })
}

const handleMoreCommand = (command, row) => {
  if (command === 'download') handleDownloadCookie(row)
  else if (command === 'upload') handleUploadCookie(row)
  else if (command === 'environment') openAccountEnvironment(row)
  else if (command === 'pause-automation' || command === 'resume-automation') handleAutomationCommand(row)
  else if (command === 'seed') handleSeedChannels(row)
  else if (command === 'relogin') handleReLogin(row)
  else if (command === 'delete') handleDelete(row)
}

const retryInteractiveLogin = () => {
  startInteractiveLogin(
    currentAccountName.value || accountForm.name,
    currentAccountId.value || (reLoginMode.value ? accountForm.id : null),
    currentInteractivePlatform.value
  )
}

const sendRemoteInput = (kind, payload = {}) => {
  // collecting 阶段（视频号多频道保存中）也必须能发指令，否则「切换频道」点了没反应
  if (!interactiveLoginId.value || !interactiveBrowserLive.value) return
  http.post(
    '/interactiveLogin/input',
    { id: interactiveLoginId.value, kind, payload },
    { silent: true }
  ).catch(() => {})
  // 用户操作后补拉一次最新画面；后台自动轮询仍由状态版本统一节流。
  if (interactiveActionRefreshTimer) clearTimeout(interactiveActionRefreshTimer)
  interactiveActionRefreshTimer = window.setTimeout(() => {
    interactiveActionRefreshTimer = null
    refreshInteractiveFrame({ force: true })
  }, 120)
}

const remotePoint = (event) => {
  const image = interactiveImageRef.value
  if (!image) return { x: 0, y: 0 }
  const rect = image.getBoundingClientRect()
  const naturalWidth = image.naturalWidth || 1280
  const naturalHeight = image.naturalHeight || 900
  const scale = Math.min(rect.width / naturalWidth, rect.height / naturalHeight)
  const contentWidth = naturalWidth * scale
  const contentHeight = naturalHeight * scale
  const offsetX = (rect.width - contentWidth) / 2
  const offsetY = (rect.height - contentHeight) / 2
  return {
    x: Math.max(0, Math.min(1279, ((event.clientX - rect.left - offsetX) / contentWidth) * 1280)),
    y: Math.max(0, Math.min(899, ((event.clientY - rect.top - offsetY) / contentHeight) * 900))
  }
}

const startRemotePointer = (event) => {
  remotePointerDown.value = true
  event.currentTarget?.setPointerCapture?.(event.pointerId)
  sendRemoteInput('mouse_down', remotePoint(event))
}

const moveRemotePointer = (event) => {
  if (!remotePointerDown.value) return
  const now = Date.now()
  if (now - remoteLastMoveAt < 45) return
  remoteLastMoveAt = now
  sendRemoteInput('mouse_move', remotePoint(event))
}

const endRemotePointer = (event) => {
  if (!remotePointerDown.value) return
  remotePointerDown.value = false
  sendRemoteInput('mouse_move', remotePoint(event))
  sendRemoteInput('mouse_up', remotePoint(event))
}

const scrollRemoteBrowser = (event) => {
  if (event.ctrlKey) {
    if (event.deltaY < 0) zoomRemoteIn()
    else zoomRemoteOut()
    return
  }
  sendRemoteInput('scroll', { deltaY: event.deltaY })
}

const sendRemoteText = () => {
  const text = remoteInputText.value
  if (!text) return
  sendRemoteInput('text', { text })
  remoteInputText.value = ''
}

const sendRemoteKey = (key) => {
  sendRemoteInput('key', { key })
}

const reloadRemoteBrowser = () => {
  sendRemoteInput('reload')
}

// 视频号：让登录窗口回到「选择视频号登录」频道列表（同一次会话内切换频道，
// 不会产生新登录，所以不会把刚保存的频道挤下线）。
const switchTencentChannel = () => {
  if (!interactiveLoginId.value) return
  sendRemoteInput('switch_channel')
  ElMessage.info('正在回到频道选择页…选定下一个视频号后会自动保存')
}

// 把后端推送的登录中间态转成用户看得懂的提示。
// 关键点：手机端提示"登录成功"后，界面必须立刻给出反馈，
// 否则用户完全无法判断自己是不是还在等。
const applyLoginStatusEvent = (eventName) => {
  const map = {
    scanned: '已扫码！请在手机上确认登录',
    confirmed: '手机端已确认，正在保存登录状态...',
    qrcode_expired: '二维码已过期，正在自动刷新...',
    no_qrcode: '未能自动读取二维码，请直接扫描浏览器窗口中的二维码'
  }
  const text = map[eventName]
  if (text) {
    loginProgressText.value = text
  }
}

// 建立SSE连接
const connectSSE = async (platform, name, accountId = null, options = {}) => {
  // 关闭可能存在的连接
  closeSSEConnection()
  qrZoom.value = 1

  const authMethod = platform === '抖音' ? (options.authMethod || 'qr') : 'qr'
  loginMethod.value = authMethod

  // 设置连接状态
  sseConnecting.value = true
  qrCodeData.value = ''
  loginStatus.value = ''
  loginErrorMessage.value = ''
  loginProgressText.value = ''
  needSecondVerify.value = false
  verifyStage.value = 'phone'
  verifyPhone.value = authMethod === 'sms' ? loginPhone.value.trim() : ''
  verifyCode.value = ''
  verifySubmitting.value = false
  directSmsFlow.value = authMethod === 'sms'
  clearVerifyCooldown()
  currentPlatform.value = platform
  currentAccountName.value = name
  currentAccountId.value = accountId
  currentLoginId.value = `${Date.now()}-${Math.random().toString(36).slice(2, 12)}`

  // 获取平台类型编号
  const type = platformMeta[platform]?.type || 1

  if (authMethod !== 'qr') {
    try {
      await http.post('/loginPrepare', {
        session: currentLoginId.value,
        type,
        id: name,
        account_id: accountId,
        auth_method: authMethod,
        phone: loginPhone.value.trim(),
        password: loginPassword.value
      })
      loginPassword.value = ''
    } catch (error) {
      sseConnecting.value = false
      directSmsFlow.value = false
      return
    }
  }

  // 创建SSE连接
  const baseUrl = API_BASE
  const accountParam = accountId ? `&account_id=${encodeURIComponent(accountId)}` : ''
  const sessionParam = `&session=${encodeURIComponent(currentLoginId.value)}`
  const url = withToken(`${baseUrl}/login?type=${type}&id=${encodeURIComponent(name)}${accountParam}${sessionParam}`)

  eventSource = new EventSource(url)

  // 监听消息
  eventSource.onmessage = (event) => {
    const data = event.data

    if (data.startsWith('LOGIN_ERROR:')) {
      loginErrorMessage.value = data.slice('LOGIN_ERROR:'.length).trim() || '抖音登录失败'
      return
    }

    // 登录进度中间态：让用户明确知道"扫码了没有 / 到哪一步了"，
    // 而不是只能对着二维码干等。
    if (data.startsWith('LOGIN_STATUS:')) {
      const event_name = data.slice('LOGIN_STATUS:'.length).trim()
      applyLoginStatusEvent(event_name)
      return
    }

    if (data === 'AUTH_SMS_CODE') {
      directSmsFlow.value = true
      needSecondVerify.value = true
      verifyStage.value = 'code'
      verifySubmitting.value = false
      return
    }

    // 抖音二次验证：先收集手机号，再收集短信验证码
    if (data === 'SECOND_VERIFY_PHONE' || data === 'SECOND_VERIFY_CODE') {
      needSecondVerify.value = true
      verifyStage.value = data === 'SECOND_VERIFY_PHONE' ? 'phone' : 'code'
      verifySubmitting.value = false
      return
    }

    // 二维码可能是 data URI、普通 URL 或纯 base64
    if (data && data !== '200' && data !== '500') {
      try {
        if (data.startsWith('data:image') || data.startsWith('http://') || data.startsWith('https://')) {
          qrCodeData.value = data
        } else {
          qrCodeData.value = `data:image/png;base64,${data}`
        }
      } catch (error) {
        // 处理二维码数据出错
      }
    }
    // 如果收到状态码
    else if (data === '200' || data === '500') {
      loginStatus.value = data
      closeSSEConnection()

      // 如果登录成功
      if (data === '200') {
        setTimeout(() => {
          // 1秒后关闭对话框并开始刷新
          setTimeout(() => {
            dialogVisible.value = false
            sseConnecting.value = false
            loginPassword.value = ''
            directSmsFlow.value = false
            reLoginMode.value = false

            // 根据是否是重新登录显示不同提示
            ElMessage.success(dialogType.value === 'edit' ? '重新登录成功' : '账号添加成功')

            // 显示更新账号信息提示
            ElMessage({
              type: 'info',
              message: '正在同步账号信息...',
              duration: 0
            })

            // 触发刷新操作
            fetchAccounts().then(() => {
              // 刷新完成后关闭提示
              ElMessage.closeAll()
              ElMessage.success('账号信息已更新')
            })
          }, 1000)
        }, 1000)
      } else {
        // 保留失败原因，直到用户重新发起登录，避免错误提示一闪而过。
        if (loginErrorMessage.value) {
          ElMessage.error(loginErrorMessage.value)
        }
        sseConnecting.value = false
        verifySubmitting.value = false
        loginPassword.value = ''
      }
    }
  }

  // 监听错误
  eventSource.onerror = (error) => {
    if (!eventSource || eventSource.readyState === EventSource.CLOSED) {
      return
    }
    console.error('SSE连接错误:', error)
    ElMessage.error('连接服务器失败，请稍后再试')
    closeSSEConnection()
    sseConnecting.value = false
  }
}

// 手动刷新二维码：重新开一个独立登录会话
const refreshLogin = () => {
  if (!currentPlatform.value || !currentAccountName.value) {
    return
  }
  ElMessage.info('正在刷新二维码')
  connectSSE(currentPlatform.value, currentAccountName.value, currentAccountId.value, { authMethod: 'qr' })
}

// 提交抖音短信二次验证
const submitSecondVerify = async (stage) => {
  if (verifySubmitting.value) return
  if (needSecondVerify.value && stage !== verifyStage.value) return
  if (!currentLoginId.value) {
    ElMessage.error('登录会话已失效，请重新发起登录')
    return
  }
  if (stage === 'phone' && !verifyPhone.value.trim()) {
    ElMessage.warning('请先输入手机号')
    return
  }
  if (stage === 'code' && !verifyCode.value.trim()) {
    ElMessage.warning('请先输入短信验证码')
    return
  }

  verifySubmitting.value = true
  try {
    await http.post('/loginVerify', {
      id: currentLoginId.value,
      phone: verifyPhone.value.trim(),
      code: verifyCode.value.trim(),
      stage
    })
    if (stage === 'phone') {
      ElMessage.info('手机号已提交，正在请求抖音发送验证码')
      startVerifyCooldown(60)
    } else {
      verifySubmitted.value = true
      ElMessage.success('验证码已提交，正在等待抖音确认')
    }
  } catch (error) {
    // 请求工具已经统一弹出错误提示
  } finally {
    verifySubmitting.value = false
  }
}

// 提交账号表单
const submitAccountForm = () => {
  accountFormRef.value.validate(async (valid) => {
    if (valid) {
      if (dialogType.value === 'add' || reLoginMode.value) {
        // 覆盖已有账号时复用该账号 id（只刷新 Cookie）；新建则传 null 让后端 INSERT
        const replacing = !reLoginMode.value && loginTarget.value === 'existing'
        if (replacing && !selectedSlotId.value) {
          ElMessage.warning('请选择要覆盖的账号')
          return
        }
        // 名称选填：覆盖模式沿用原账号名；新建留空时自动生成（如"抖音账号2"）
        let name = accountForm.name.trim()
        if (!name) {
          const slot = replacing
            ? slotAccounts.value.find(item => item.id === selectedSlotId.value)
            : null
          if (slot) {
            name = slot.name
          } else {
            const samePlatformCount = accountStore.accounts.filter(
              acc => acc.platform === accountForm.platform
            ).length
            name = `${accountForm.platform}账号${samePlatformCount + 1}`
          }
          accountForm.name = name
        }
        const accountId = reLoginMode.value
          ? accountForm.id
          : (replacing ? selectedSlotId.value : null)
        // 抖音、小红书、视频号都走"官方登录窗口"：把平台真实登录页拉到对话框里，
        // 用户直接在上面扫码/输验证码，和官方页面完全一致。
        const interactiveKey = INTERACTIVE_PLATFORMS[accountForm.platform]
        if (interactiveKey) {
          currentInteractivePlatform.value = interactiveKey
          await startInteractiveLogin(accountForm.name, accountId, interactiveKey)
        } else {
          // 其他平台继续使用现有二维码 SSE 登录流程。
          await connectSSE(accountForm.platform, accountForm.name, accountId, { authMethod: 'qr' })
        }
      } else {
        // 编辑账号逻辑
        try {
          // 将平台名称转换为类型数字
          const type = platformMeta[accountForm.platform]?.type || 1;

          const res = await accountApi.updateAccount({
            id: accountForm.id,
            type: type,
            userName: accountForm.name
          })
          if (res.code === 200) {
            // 更新状态管理中的账号
            const updatedAccount = {
              id: accountForm.id,
              name: accountForm.name,
              platform: accountForm.platform,
              status: accountForm.status // Keep the existing status
            };
            accountStore.updateAccount(accountForm.id, updatedAccount)
            ElMessage.success('更新成功')
            dialogVisible.value = false
            // 刷新账号列表
            fetchAccounts()
          } else {
            ElMessage.error(res.msg || '更新账号失败')
          }
        } catch (error) {
          console.error('更新账号失败:', error)
          ElMessage.error('更新账号失败')
        }
      }
    } else {
      return false
    }
  })
}

const suspendInteractiveResources = () => {
  accountPageActive = false
  if (interactiveCompletionTimer) {
    clearTimeout(interactiveCompletionTimer)
    interactiveCompletionTimer = null
  }
  clearInteractiveTimers()
  clearVerifyCooldown()
  closeSSEConnection()
  closeInteractiveLogin()
  dialogVisible.value = false
}

const handleVisibilityChange = () => {
  if (document.hidden) {
    clearInteractiveTimers()
    clearVerifyCooldown()
    return
  }
  if (accountPageActive && interactiveBrowserLive.value) startInteractivePolling()
}

onMounted(() => {
  accountPageActive = true
  document.addEventListener('visibilitychange', handleVisibilityChange)
})

onActivated(() => {
  accountPageActive = true
  if (interactiveBrowserLive.value) startInteractivePolling()
})

// App.vue 使用 KeepAlive，切走路由不会触发 onBeforeUnmount。必须在这里
// 主动关闭 SSE、画面轮询和后端登录窗口，否则它们会在后台持续运行。
onDeactivated(suspendInteractiveResources)

onBeforeUnmount(() => {
  document.removeEventListener('visibilitychange', handleVisibilityChange)
  suspendInteractiveResources()
})
</script>

<style lang="scss" scoped>
@use '@/styles/variables.scss' as *;

@keyframes rotate {
  from {
    transform: rotate(0deg);
  }
  to {
    transform: rotate(360deg);
  }
}

.account-management {
  padding-bottom: 32px;

  .account-intro {
    display: flex;
    align-items: flex-start;
    justify-content: space-between;
    gap: 20px;
    margin-bottom: 18px;
    padding: 18px 20px;
    border: 1px solid $border-lighter;
    border-radius: 12px;
    background: $bg-color-raised;

    h2 {
      margin: 0;
      color: $text-primary;
      font-size: 17px;
      font-weight: 600;
    }

    p {
      max-width: 760px;
      margin: 7px 0 0;
      color: $text-secondary;
      font-size: 12px;
      line-height: 1.7;
    }
  }

  .transport-list {
    display: flex;
    flex-direction: column;
    gap: 10px;
    width: 100%;
  }

  .transport-item {
    display: flex;
    flex-direction: column;
    gap: 4px;
    padding: 10px 12px;
    border: 1px solid var(--el-border-color-lighter);
    border-radius: 6px;
  }

  .transport-head {
    display: flex;
    align-items: center;
    gap: 8px;
  }

  .transport-name {
    font-weight: 600;
    font-size: 13px;
  }

  .transport-desc {
    color: #909399;
    font-size: 12px;
    line-height: 1.6;
  }

  .direct-login-hint {
    margin: -8px 0 14px 80px;
    color: #909399;
    font-size: 12px;
    line-height: 1.6;
  }

  .account-tabs {
    overflow: hidden;
    background-color: $paper;
    box-shadow: none;
    
    .account-tabs-nav {
      padding: 0 24px;
    }

    :deep(.el-tabs__header) {
      margin-bottom: 0;
    }

    :deep(.el-tabs__content) {
      display: none;
    }
  }
  
  // 健康度列：最后校验时间 + 失效原因 + 单账号复检
  .automation-cell {
    display: flex;
    flex-direction: column;
    align-items: flex-start;
    gap: 4px;
  }

  .automation-until {
    color: var(--el-text-color-secondary);
    font-size: 11px;
    line-height: 1.2;
  }

  .health-cell {
    display: flex;
    align-items: center;
    gap: 6px;
    font-size: 12px;
    color: var(--el-text-color-secondary);
    white-space: nowrap;
  }

  .check-time {
    color: $text-secondary;
    font-size: 11px;
  }

  .health-note {
    padding-left: 6px;
    color: $text-secondary;
    border-left: 1px solid $border-light;
    font-size: 11px;
  }

  .health-note.is-danger {
    color: $danger-color;
    border-left-color: #efd6d4;
  }

  .recheck-button {
    margin-left: auto;
  }

  .session-days {
    font-size: 12px;
    font-weight: 600;

    &.is-ok {
      color: #2f9e44;
    }

    &.is-warning {
      color: #d98324;
    }

    &.is-danger {
      color: $danger-color;
    }

    &.is-muted {
      color: $text-secondary;
      font-weight: 400;
    }
  }

  // "未检测"时的检测入口
  .dm-probe-button {
    margin-top: 4px;
    font-size: 12px;
  }

  // 发布自检结论（可发布 / 无权限 / 需重新登录 …）
  .publish-check-tag {
    margin-top: 4px;
    margin-left: 6px;
  }

  .account-list-container {
    .account-toolbar {
      display: flex;
      align-items: center;
      justify-content: space-between;
      gap: 16px;
      padding: 20px 0;
    }

    .account-search {
      width: min(340px, 100%);
    }

    // 筛选提示：避免"从今天页点账号跳过来 → 列表只剩一条"被误认为账号丢失
    .account-filter-hint {
      display: flex;
      align-items: center;
      gap: 10px;
      margin: -6px 0 10px;
      padding: 8px 12px;
      border-radius: 8px;
      background: #f2f6ff;
      border: 1px solid #dbe6ff;
      color: #38518f;
      font-size: 12px;
    }

    .action-buttons {
      display: flex;
      align-items: center;
      gap: 8px;
      flex-wrap: wrap;

      .el-icon.is-loading {
        animation: rotate 1s linear infinite;
      }
    }
    
    .account-list {
      margin-bottom: 0;
    }
    
    .empty-data {
      padding: 40px 0;
    }
  }
  
  .table-scroll-hint {
    display: none;
    margin: 0 0 8px;
    color: $text-secondary;
    font-size: 11px;
  }

  .account-table {
    width: 100%;

    :deep(.el-table__cell) {
      padding: 10px 0;
    }
  }

  .account-mobile-list {
    display: none;
  }

  .account-mobile-card {
    padding: 14px;
    border: 1px solid $border-lighter;
    border-radius: 12px;
    background: $paper;

    &.is-attention {
      border-color: #ead6cf;
      box-shadow: inset 3px 0 0 $primary-color;
    }
  }

  .account-mobile-card__head {
    display: flex;
    align-items: flex-start;
    justify-content: space-between;
    gap: 10px;
    flex-wrap: wrap;
  }

  .account-mobile-card__head .account-identity {
    flex: 1 1 170px;
  }

  .account-mobile-status {
    display: flex;
    align-items: center;
    gap: 6px;
    flex-wrap: wrap;
  }

  .account-mobile-issue {
    margin: 10px 0 0;
    padding: 8px 10px;
    color: $danger-color;
    border: 1px solid #efd6d4;
    border-radius: 8px;
    background: $danger-color-soft;
    font-size: 12px;
    line-height: 1.55;
  }

  .account-mobile-health {
    display: grid;
    grid-template-columns: repeat(3, minmax(0, 1fr));
    gap: 8px;
    margin-top: 12px;
    padding: 10px 0;
    border-top: 1px solid $border-lighter;
    border-bottom: 1px solid $border-lighter;

    > div {
      display: flex;
      flex-direction: column;
      gap: 4px;
      min-width: 0;
    }

    span {
      color: $text-secondary;
      font-size: 11px;
    }

    strong {
      color: $text-regular;
      font-size: 12px;
      font-weight: 500;
      line-height: 1.4;
    }
  }

  .account-mobile-capabilities {
    margin-top: 10px;
    color: $text-secondary;
    font-size: 12px;

    summary {
      color: $warning-color;
      cursor: pointer;
    }

    ul {
      display: grid;
      gap: 6px;
      margin: 8px 0 0;
      padding: 0;
      list-style: none;
    }

    li {
      display: flex;
      flex-direction: column;
      gap: 2px;
      padding: 7px 9px;
      border-radius: 7px;
      background: $bg-color-raised;
    }

    li span {
      color: $text-regular;
      font-weight: 500;
    }

    li em {
      color: $text-secondary;
      font-size: 11px;
      font-style: normal;
      line-height: 1.5;
    }
  }

  .account-mobile-ok {
    margin: 10px 0 0;
    color: $success-color;
    font-size: 12px;
  }

  .account-mobile-actions {
    display: flex;
    align-items: center;
    gap: 7px;
    flex-wrap: wrap;
    margin-top: 12px;
    padding-top: 12px;
    border-top: 1px solid $border-lighter;

    :deep(.el-button + .el-button) {
      margin-left: 0;
    }

    :deep(.danger-item) {
      color: $danger-color;
    }
  }

  .account-identity {
    display: flex;
    align-items: center;
    gap: 10px;
    min-width: 0;

    .account-avatar {
      flex: 0 0 36px;
      color: #fff;
      background: linear-gradient(135deg, #a64b2a, #7b321d);
      font-size: 15px;
      font-weight: 600;
    }

    .account-copy {
      display: flex;
      flex-direction: column;
      min-width: 0;
      gap: 4px;
    }

    .account-title {
      display: flex;
      align-items: center;
      min-width: 0;
      gap: 6px;
    }

    .account-title strong {
      overflow: hidden;
      color: $text-primary;
      font-size: 13px;
      font-weight: 600;
      text-overflow: ellipsis;
      white-space: nowrap;
    }

    .account-title :deep(.el-tag) {
      flex: none;
      height: 20px;
      padding: 0 6px;
      font-size: 10px;
    }

    .account-meta {
      overflow: hidden;
      color: $text-secondary;
      font-size: 11px;
      font-family: ui-monospace, SFMono-Regular, Consolas, monospace;
      text-overflow: ellipsis;
      white-space: nowrap;
    }

    :deep(.el-avatar) {
      flex: none;
    }
  }

  .runtime-cell {
    display: flex;
    flex-direction: column;
    align-items: flex-start;
    gap: 7px;

    :deep(.el-tag) {
      max-width: 100%;
      height: 20px;
      padding: 0 6px;
      font-size: 10px;
    }
  }

  .health-session-cell {
    display: flex;
    flex-direction: column;
    gap: 6px;
    min-width: 0;
  }

  .health-summary,
  .health-detail {
    display: flex;
    align-items: center;
    min-width: 0;
    gap: 7px;
    white-space: nowrap;
  }

  .health-summary :deep(.el-button),
  .health-detail :deep(.el-button) {
    height: 20px;
    padding: 0;
    font-size: 11px;
  }

  .health-separator {
    width: 1px;
    height: 12px;
    background: $border-light;
  }

  .health-detail {
    overflow: hidden;
    color: $text-secondary;
    font-size: 11px;

    > span:first-child {
      overflow: hidden;
      text-overflow: ellipsis;
    }
  }

  .health-detail-spacer {
    flex: 1;
  }

  .status-value {
    display: inline-flex;
    align-items: center;
    gap: 7px;
    min-height: 28px;
    padding: 0;
    color: $text-secondary;
    border: 0;
    background: transparent;
    font-size: 12px;
    cursor: default;
  }

  .status-value.is-danger {
    color: $danger-color;
    cursor: pointer;
  }

  .status-value.is-good {
    color: $success-color;
  }

  .status-value:disabled {
    opacity: 1;
  }

  .capability-grid {
    display: flex;
    flex-wrap: wrap;
    gap: 4px;
    max-width: 196px;
  }

  .capability-cell {
    display: flex;
    flex-direction: column;
    align-items: flex-start;
    gap: 3px;
  }

  .capability-summary {
    color: $text-secondary;
    font-size: 12px;
  }

  .capability-pill {
    display: inline-flex;
    align-items: center;
    gap: 4px;
    padding: 1px 5px;
    border: 1px solid $border-light;
    border-radius: 3px;
    background: $bg-color-raised;
    font-size: 11px;
    line-height: 17px;
    white-space: nowrap;
  }

  .capability-name {
    color: $text-primary;
    font-weight: 500;
  }

  .capability-state {
    color: currentColor;
  }

  .capability-pill.is-ready {
    color: $success-color;
    border-color: #cce5d8;
    background: #f2faf6;
  }

  .capability-pill.is-blocked {
    color: $danger-color;
    border-color: #efd6d4;
    background: #fff6f5;
  }

  .capability-pill.is-unknown {
    color: $warning-color;
    border-color: #f0dfba;
    background: #fffbf2;
  }

  .capability-pill.is-unsupported {
    color: $text-secondary;
    background: $bg-color-page;
  }

  .egress-panel {
    display: flex;
    flex-direction: column;
    gap: 8px;
    width: 100%;
  }

  .egress-grid {
    display: grid;
    grid-template-columns: 78px 1fr;
    gap: 5px 10px;
    padding: 10px 12px;
    border: 1px solid $border-lighter;
    border-radius: 4px;
    background: $bg-color-raised;
    font-size: 12px;
  }

  .egress-actions {
    display: flex;
    align-items: center;
    gap: 8px;
    flex-wrap: wrap;
  }

  .egress-ip {
    color: $text-primary;
    font-family: ui-monospace, SFMono-Regular, Consolas, monospace;
  }

  .egress-muted,
  .egress-hint {
    color: $text-secondary;
    font-size: 11px;
  }

  .egress-error {
    overflow: hidden;
    color: $danger-color;
    font-size: 11px;
    line-height: 1.5;
    text-overflow: ellipsis;
    white-space: nowrap;
  }

  .status-square {
    width: 6px;
    height: 6px;
    border-radius: 1px;
    background: currentColor;
  }

  .row-actions {
    display: flex;
    align-items: center;
    justify-content: flex-end;
    gap: 6px;
  }

  .row-actions :deep(.danger-item) {
    color: $danger-color;
  }

  .row-actions :deep(.el-dropdown) {
    line-height: 1;
  }

  // 设置页左侧还有分类导航，常见 1366/1440 笔记本里表格实际只剩约 900px。
  // 账号行包含健康、能力与操作三组信息，这时切到卡片比继续压缩列宽更好读。
  @media (max-width: 1500px) {
    .account-table {
      display: none;
    }

    .account-mobile-list {
      display: grid;
      gap: 10px;
      padding: 0 16px 16px;
    }

    .table-scroll-hint {
      display: none;
    }
  }

  @media (max-width: 760px) {
    .account-tabs {
      .account-tabs-nav {
        padding: 0 16px;
      }
    }

    .account-list-container {
      .account-toolbar {
        align-items: stretch;
        flex-direction: column;
      }

      .account-search {
        width: 100%;
      }
    }

  }

  .official-login-note {
    display: flex;
    flex-direction: column;
    gap: 4px;
    line-height: 1.55;
    color: #606266;
    font-size: 12px;

    strong {
      color: #303133;
      font-size: 13px;
    }

    // "能保活多久"提示：授权前就能看到，不用签完再去猜
    .keepalive-note {
      margin-top: 2px;
      padding: 6px 8px;
      border-radius: 4px;
      background: #f4f8ff;
      color: #4a5a75;
      line-height: 1.6;

      strong {
        font-size: 12px;
        color: #1f6feb;
      }
    }
  }

  .login-target {
    display: flex;
    flex-direction: column;
    gap: 8px;
    width: 100%;

    .login-target-select {
      width: 100%;
    }

    .login-target-hint {
      color: #909399;
      font-size: 12px;
      line-height: 1.5;
    }
  }

  .interactive-login-panel {
    margin: 8px 0 18px;
    border: 1px solid #dcdfe6;
    border-radius: 10px;
    overflow: hidden;
    background: #f5f7fa;

    .interactive-login-status {
      display: flex;
      align-items: center;
      justify-content: space-between;
      gap: 12px;
      min-height: 38px;
      padding: 7px 12px;
      color: #606266;
      font-size: 13px;
      background: #fff;
      border-bottom: 1px solid #ebeef5;

      &.success { color: #529b2e; }
      &.failed, &.expired { color: #c45656; }
    }

    .remote-browser-stage {
      position: relative;
      width: 100%;
      min-height: 360px;
      max-height: 66vh;
      background: #111827;
      user-select: none;
      touch-action: none;
      cursor: default;

      &.dragging { cursor: grabbing; }

      img {
        display: block;
        width: 100%;
        height: auto;
        max-height: 66vh;
        margin: 0 auto;
        object-fit: contain;
        pointer-events: auto;
      }
    }

    .remote-zoom-row {
      display: flex;
      align-items: center;
      gap: 8px;
      padding: 8px 12px;
      background: #fff;
      border-top: 1px solid #ebeef5;
      color: #606266;
      font-size: 12px;

      .remote-zoom-value {
        min-width: 44px;
        text-align: center;
      }

      .remote-zoom-hint {
        color: #909399;
      }
    }

    .remote-browser-loading {
      height: 420px;
      display: flex;
      align-items: center;
      justify-content: center;
      gap: 10px;
      color: #dcdfe6;

      .el-icon { animation: rotate 1s linear infinite; }
    }

    .remote-browser-controls {
      padding: 10px 12px 12px;
      background: #fff;
      border-top: 1px solid #ebeef5;

      .remote-key-row {
        display: flex;
        align-items: center;
        flex-wrap: wrap;
        gap: 6px;
        margin-top: 8px;
        color: #909399;
        font-size: 12px;

        .el-button + .el-button { margin-left: 0; }
      }
    }
  }

  .qrcode-container {
    margin-top: 20px;
    display: flex;
    flex-direction: column;
    align-items: center;
    justify-content: center;
    min-height: 250px;
    
    .qrcode-wrapper {
      text-align: center;
      
      .qrcode-tip {
        margin-bottom: 15px;
        color: #606266;
      }
      
      .qrcode-image {
        width: 200px;
        height: auto;
        border: 1px solid #ebeef5;
        background-color: black;
      }

      .qr-zoom-row {
        display: flex;
        align-items: center;
        justify-content: center;
        gap: 8px;
        margin-top: 8px;
        color: #606266;
        font-size: 12px;

        .qr-zoom-value {
          min-width: 44px;
          text-align: center;
        }
      }

      .refresh-qrcode-button {
        margin-top: 10px;
      }

      // 登录进度提示：扫码/确认/刷新等中间态，让用户知道系统在等什么
      .qrcode-progress {
        display: inline-flex;
        align-items: center;
        gap: 6px;
        margin: 12px 0 0;
        padding: 6px 14px;
        border-radius: 16px;
        font-size: 13px;
        color: #67c23a;
        background-color: #f0f9eb;
        border: 1px solid #e1f3d8;

        .el-icon {
          font-size: 14px;
        }
      }
    }

    .verify-wrapper {
      width: 100%;
      display: flex;
      flex-direction: column;
      align-items: stretch;
      gap: 12px;
      padding: 0 20px;

      .qrcode-tip {
        text-align: center;
        color: #606266;
      }

      .verify-hint {
        margin: 0;
        color: #909399;
        font-size: 12px;
        line-height: 1.6;
        text-align: center;
      }
    }
    
    .loading-wrapper, .success-wrapper, .error-wrapper {
      display: flex;
      flex-direction: column;
      align-items: center;
      justify-content: center;
      gap: 10px;
      
      .el-icon {
        font-size: 48px;
        
        &.is-loading {
          animation: rotate 1s linear infinite;
        }
      }
      
      span {
        font-size: 16px;
      }
    }
    
    .success-wrapper .el-icon {
      color: #67c23a;
    }
    
    .error-wrapper .el-icon {
      color: #f56c6c;
    }
  }
}
</style>
