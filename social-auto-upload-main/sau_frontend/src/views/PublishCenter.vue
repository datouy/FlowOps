<template>
  <div class="publish-center">
    <header class="page-heading">
      <div class="page-heading__copy">
        <h1>发布中心</h1>
        <p>选择素材、账号和平台，完成内容设置后提交发布或审核。</p>
      </div>
      <div class="page-heading__actions">
        <el-button :loading="batchPublishing" @click="batchPublish">批量发布</el-button>
        <el-button type="primary" @click="addTab">
          <el-icon><Plus /></el-icon>
          新建发布
        </el-button>
      </div>
    </header>

    <!-- 等待验证码提示 -->
    <div v-if="verifyRequest && !verifyDialogVisible" class="verify-pending-banner">
      <el-icon class="verify-pending-icon"><WarningFilled /></el-icon>
      <span class="verify-pending-text">
        发布任务正在等待验证码<span v-if="verifyRequest.account_name">（{{ verifyRequest.account_name }}）</span>
      </span>
      <el-button type="warning" size="small" @click="openVerifyDialog">输入验证码</el-button>
    </div>

    <!-- Tab管理区域 -->
    <div class="tab-management">
      <div class="tab-header">
        <div class="tab-list">
          <div 
            v-for="tab in tabs" 
            :key="tab.name"
            :class="['tab-item', { active: activeTab === tab.name }]"
            @click="activeTab = tab.name"
          >
            <span>{{ tab.label }}</span>
            <el-icon 
              v-if="tabs.length > 1"
              class="close-icon" 
              @click.stop="removeTab(tab.name)"
            >
              <Close />
            </el-icon>
          </div>
        </div>
      </div>
    </div>

    <!-- 内容区域 -->
    <div class="publish-content">
      <div class="tab-content-wrapper">
        <div 
          v-for="tab in tabs" 
          :key="tab.name"
          v-show="activeTab === tab.name"
          class="tab-content"
        >
          <!-- 发布状态提示 -->
          <div v-if="tab.publishStatus" class="publish-status">
            <el-alert
              :title="tab.publishStatus.message"
              :type="tab.publishStatus.type"
              :closable="false"
              show-icon
            />
          </div>

          <!-- 素材上传区域 -->
          <div class="upload-section">
            <h3>{{ isImageText(tab) ? '图文图片' : '视频' }}</h3>
            <div class="upload-options">
              <el-button type="primary" @click="showUploadOptions(tab)" class="upload-btn">
                <el-icon><Upload /></el-icon>
                {{ isImageText(tab) ? '上传图片' : '上传视频' }}
              </el-button>
            </div>
            
            <!-- 已上传文件列表 -->
            <div v-if="tab.fileList.length > 0" class="uploaded-files">
              <h4>已上传文件：</h4>
              <div class="file-list">
                <div v-for="(file, index) in tab.fileList" :key="index" class="file-item">
                  <el-link :href="file.url" target="_blank" type="primary">{{ file.name }}</el-link>
                  <span class="file-size">{{ (file.size / 1024 / 1024).toFixed(2) }}MB</span>
                  <el-button type="danger" size="small" @click="removeFile(tab, index)">删除</el-button>
                </div>
              </div>
            </div>
          </div>

          <!-- 上传选项弹窗 -->
          <el-dialog
            v-model="uploadOptionsVisible"
            title="选择上传方式"
            width="400px"
            class="upload-options-dialog"
          >
            <div class="upload-options-content">
              <el-button type="primary" @click="selectLocalUpload" class="option-btn">
                <el-icon><Upload /></el-icon>
                本地上传
              </el-button>
              <el-button type="success" @click="selectMaterialLibrary" class="option-btn">
                <el-icon><Folder /></el-icon>
                素材库
              </el-button>
            </div>
          </el-dialog>

          <!-- 本地上传弹窗 -->
          <el-dialog
            v-model="localUploadVisible"
            title="本地上传"
            width="600px"
            class="local-upload-dialog"
          >
            <el-upload
              class="video-upload"
              drag
              :auto-upload="true"
              :action="`${apiBaseUrl}/upload`"
              :on-success="(response, file) => handleUploadSuccess(response, file, currentUploadTab)"
              :on-error="handleUploadError"
              multiple
              :accept="uploadAccept"
              :headers="uploadHeaders"
            >
              <el-icon class="el-icon--upload"><Upload /></el-icon>
              <div class="el-upload__text">
                将{{ currentUploadTab?.contentType === 'image-text' ? '图片' : '视频' }}文件拖到此处，或<em>点击上传</em>
              </div>
              <template #tip>
                <div class="el-upload__tip">
                  {{ currentUploadTab?.contentType === 'image-text' ? '视频号图文支持多张 JPG、PNG、WebP 图片' : '支持MP4、AVI等视频格式，可上传多个文件' }}
                </div>
              </template>
            </el-upload>
          </el-dialog>

          <!-- 批量发布进度对话框 -->
          <el-dialog
            v-model="batchPublishDialogVisible"
            title="批量发布进度"
            width="500px"
            :close-on-click-modal="false"
            :close-on-press-escape="false"
            :show-close="false"
          >
            <div class="publish-progress">
              <el-progress 
                :percentage="publishProgress"
                :status="publishProgress === 100 ? 'success' : ''"
              />
              <div v-if="currentPublishingTab" class="current-publishing">
                正在发布：{{ currentPublishingTab.label }}
              </div>
              
              <!-- 发布结果列表 -->
              <div class="publish-results" v-if="publishResults.length > 0">
                <div 
                  v-for="(result, index) in publishResults" 
                  :key="index"
                  :class="['result-item', result.status]"
                >
                  <el-icon v-if="result.status === 'success'"><Check /></el-icon>
                  <el-icon v-else-if="result.status === 'error'"><Close /></el-icon>
                  <el-icon v-else><InfoFilled /></el-icon>
                  <span class="label">{{ result.label }}</span>
                  <span class="message">{{ result.message }}</span>
                </div>
              </div>
            </div>
            
            <template #footer>
              <div class="dialog-footer">
                <el-button 
                  @click="cancelBatchPublish" 
                  :disabled="publishProgress === 100"
                >
                  取消发布
                </el-button>
                <el-button 
                  type="primary" 
                  @click="batchPublishDialogVisible = false"
                  v-if="publishProgress === 100"
                >
                  关闭
                </el-button>
              </div>
            </template>
          </el-dialog>

          <!-- 素材库选择弹窗 -->
          <el-dialog
            v-model="materialLibraryVisible"
            title="选择素材"
            width="800px"
            class="material-library-dialog"
          >
            <div class="material-library-content">
              <el-checkbox-group v-model="selectedMaterials">
                <div class="material-list">
                  <div
                    v-for="material in materials"
                    :key="material.id"
                    class="material-item"
                  >
                    <el-checkbox :label="material.id" class="material-checkbox">
                      <div class="material-info">
                        <div class="material-name">{{ material.filename }}</div>
                        <div class="material-details">
                          <span class="file-size">{{ material.filesize }}MB</span>
                          <span class="upload-time">{{ material.upload_time }}</span>
                        </div>
                      </div>
                    </el-checkbox>
                  </div>
                </div>
              </el-checkbox-group>
            </div>
            <template #footer>
              <div class="dialog-footer">
                <el-button @click="materialLibraryVisible = false">取消</el-button>
                <el-button type="primary" @click="confirmMaterialSelection">确定</el-button>
              </div>
            </template>
          </el-dialog>

          <!-- 账号选择 -->
          <div class="account-section">
            <h3>账号</h3>
            <div class="account-display">
              <div class="selected-accounts">
                <el-tag
                  v-for="(account, index) in tab.selectedAccounts"
                  :key="index"
                  closable
                  @close="removeAccount(tab, index)"
                  class="account-tag"
                >
                  {{ getAccountDisplayName(account) }}
                </el-tag>
              </div>
              <el-button 
                type="primary" 
                plain 
                @click="openAccountDialog(tab)"
                class="select-account-btn"
              >
                选择账号
              </el-button>
            </div>
          </div>

          <!-- 账号选择弹窗 -->
          <el-dialog
            v-model="accountDialogVisible"
            title="选择账号"
            width="600px"
            class="account-dialog"
          >
            <div class="account-dialog-content">
              <div class="account-dialog-toolbar">
                <el-radio-group v-model="dialogPlatformFilter" size="small">
                  <el-radio-button label="全部">全部平台</el-radio-button>
                  <el-radio-button
                    v-for="platform in dialogPlatformOptions"
                    :key="platform"
                    :label="platform"
                  >
                    {{ platform }}
                  </el-radio-button>
                </el-radio-group>
                <div class="account-dialog-actions">
                  <el-button size="small" @click="selectAllFiltered">全选当前</el-button>
                  <el-button size="small" @click="clearFiltered">取消全选</el-button>
                </div>
              </div>
              <el-checkbox-group v-model="tempSelectedAccounts">
                <div class="account-list">
                  <el-checkbox
                    v-for="account in filteredDialogAccounts"
                    :key="account.id"
                    :label="account.id"
                    class="account-item"
                  >
                    <div class="account-info">
                      <span class="account-name">{{ account.name }}</span>                      
                      <span class="account-platform-tag">{{ account.platform }}</span>
                    </div>
                  </el-checkbox>
                </div>
              </el-checkbox-group>
            </div>

            <template #footer>
              <div class="dialog-footer">
                <el-button @click="accountDialogVisible = false">取消</el-button>
                <el-button type="primary" @click="confirmAccountSelection">确定</el-button>
              </div>
            </template>
          </el-dialog>

          <!-- 平台选择 -->
          <div class="platform-section">
            <h3>平台</h3>
            <el-radio-group v-model="tab.selectedPlatform" class="platform-radios" @change="handlePlatformChange(tab)">
              <el-radio 
                v-for="platform in platforms" 
                :key="platform.key"
                :label="platform.key"
                class="platform-radio"
              >
                {{ platform.name }}
              </el-radio>
            </el-radio-group>
            <div v-if="supportsImageText(tab.selectedPlatform)" class="content-type-section">
              <span class="content-type-label">{{ platformName(tab.selectedPlatform) }}内容类型</span>
              <el-radio-group v-model="tab.contentType" size="small">
                <el-radio-button value="video">视频</el-radio-button>
                <el-radio-button value="image-text">图文</el-radio-button>
              </el-radio-group>
            </div>
          </div>

          <!-- 原创声明 -->
          <div class="original-section">
            <el-checkbox
              v-model="tab.isOriginal"
              label="声明原创"
              class="original-checkbox"
            />
          </div>

          <!-- 草稿选项 (仅在视频号可见) -->
          <div v-if="platformSupports(tab.selectedPlatform, 'supportsDraft')" class="draft-section">
            <el-checkbox
              v-model="tab.isDraft"
              :label="`${platformName(tab.selectedPlatform)}仅保存草稿(用手机发布)`"
              class="draft-checkbox"
            />
          </div>

          <!-- 标签 (仅在抖音可见) -->
          <div v-if="tab.selectedPlatform === 3" class="product-section">
            <h3>商品链接</h3>
            <el-input
              v-model="tab.productTitle"
              type="text"
              :rows="1"
              placeholder="请输入商品名称"
              maxlength="200"
              class="product-name-input"
            />
            <el-input
              v-model="tab.productLink"
              type="text"
              :rows="1"
              placeholder="请输入商品链接"
              maxlength="200"
              class="product-link-input"
            />
          </div>

          <!-- 标题输入 -->
          <div class="title-section">
            <h3>标题</h3>
            <el-input
              v-model="tab.title"
              type="textarea"
              :rows="2"
              placeholder="请输入标题"
              :maxlength="titleMaxLength(tab)"
              show-word-limit
              class="title-input"
            />
          </div>

          <!-- 正文描述输入 -->
          <div class="title-section">
            <h3>正文描述<span class="section-hint">（选填，AI 生成的内容会自动填入这里）</span></h3>
            <el-input
              v-model="tab.desc"
              type="textarea"
              :rows="5"
              placeholder="请输入正文描述"
              :maxlength="descriptionMaxLength(tab)"
              show-word-limit
              class="title-input"
            />
          </div>

          <!-- 话题输入 -->
          <div class="topic-section">
            <h3>话题</h3>
            <div class="topic-display">
              <div class="selected-topics">
                <el-tag
                  v-for="(topic, index) in tab.selectedTopics"
                  :key="index"
                  closable
                  @close="removeTopic(tab, index)"
                  class="topic-tag"
                >
                  #{{ topic }}
                  <span v-if="topicPlayText(tab, topic)" class="topic-tag-count">
                    {{ topicPlayText(tab, topic) }}
                  </span>
                </el-tag>
              </div>
              <el-button 
                type="primary" 
                plain 
                @click="openTopicDialog(tab)"
                class="select-topic-btn"
              >
                添加话题
              </el-button>
            </div>
          </div>

          <!-- 添加话题弹窗 -->
          <el-dialog
            v-model="topicDialogVisible"
            title="添加话题"
            width="600px"
            class="topic-dialog"
            @closed="handleTopicDialogClosed"
          >
            <div class="topic-dialog-content">
              <!-- 自定义话题输入 -->
              <div class="custom-topic-input">
                <el-input
                  v-model="customTopic"
                  :placeholder="isDouyinTopicTab ? '搜索抖音话题，例如：旅行攻略' : '输入自定义话题'"
                  class="custom-input"
                  @input="scheduleDouyinTopicSearch"
                  @keyup.enter="addCustomTopic"
                >
                  <template #prepend>#</template>
                </el-input>
                <el-button type="primary" @click="addCustomTopic">添加</el-button>
              </div>

              <div v-if="isDouyinTopicTab" class="douyin-topic-results" v-loading="douyinTopicsLoading">
                <div class="topic-results-heading">
                  <h4>抖音联想话题</h4>
                  <span>播放量由抖音官方实时返回</span>
                </div>
                <div v-if="douyinTopicResults.length" class="topic-result-list">
                  <button
                    v-for="item in douyinTopicResults"
                    :key="item.cid || item.name"
                    type="button"
                    class="topic-result-item"
                    :class="{ 'is-selected': currentTab?.selectedTopics?.includes(item.name) }"
                    :aria-pressed="currentTab?.selectedTopics?.includes(item.name)"
                    @click="toggleDouyinTopic(item)"
                  >
                    <span class="topic-result-name">#{{ item.name }}</span>
                    <span class="topic-result-count">{{ formatTopicPlayCount(item.viewCount) }}次播放</span>
                  </button>
                </div>
                <div v-else-if="douyinTopicError" class="topic-search-state is-error">
                  {{ douyinTopicError }}
                </div>
                <div v-else-if="!douyinTopicsLoading" class="topic-search-state">
                  {{ douyinTopicSearched ? '没有找到匹配话题，可直接输入完整名称添加' : '输入关键词后显示抖音官方话题及播放次数' }}
                </div>
              </div>

              <!-- 其它平台仍使用通用推荐话题 -->
              <div v-else class="recommended-topics">
                <h4>推荐话题</h4>
                <div class="topic-grid">
                  <el-button
                    v-for="topic in recommendedTopics"
                    :key="topic"
                    :type="currentTab?.selectedTopics?.includes(topic) ? 'primary' : 'default'"
                    @click="toggleRecommendedTopic(topic)"
                    class="topic-btn"
                  >
                    {{ topic }}
                  </el-button>
                </div>
              </div>
            </div>

            <template #footer>
              <div class="dialog-footer">
                <el-button @click="topicDialogVisible = false">取消</el-button>
                <el-button type="primary" @click="confirmTopicSelection">确定</el-button>
              </div>
            </template>
          </el-dialog>

          <!-- 定时发布 -->
          <div class="schedule-section review-section">
            <h3>团队审核</h3>
            <span class="section-note">是否需要审核由服务端按当前角色和团队策略决定；客户端开关不参与授权判断。</span>
          </div>
          <div v-if="platformSupports(tab.selectedPlatform, 'supportsTimer')" class="schedule-section">
            <h3>定时发布</h3>
            <div class="schedule-controls">
              <el-switch
                v-model="tab.scheduleEnabled"
                active-text="定时发布"
                inactive-text="立即发布"
              />
              <div v-if="tab.scheduleEnabled" class="schedule-settings">
                <div class="schedule-item">
                  <span class="label">每天发布视频数：</span>
                  <el-select v-model="tab.videosPerDay" placeholder="选择发布数量">
                    <el-option
                      v-for="num in 55"
                      :key="num"
                      :label="num"
                      :value="num"
                    />
                  </el-select>
                </div>
                <div class="schedule-item">
                  <span class="label">每天发布时间：</span>
                  <el-time-select
                    v-for="(time, index) in tab.dailyTimes"
                    :key="index"
                    v-model="tab.dailyTimes[index]"
                    start="00:00"
                    step="00:30"
                    end="23:30"
                    placeholder="选择时间"
                  />
                  <el-button
                    v-if="tab.dailyTimes.length < tab.videosPerDay"
                    type="primary"
                    size="small"
                    @click="tab.dailyTimes.push('10:00')"
                  >
                    添加时间
                  </el-button>
                </div>
                <div class="schedule-item">
                  <span class="label">开始天数：</span>
                  <el-select v-model="tab.startDays" placeholder="选择开始天数">
                    <el-option :label="'明天'" :value="0" />
                    <el-option :label="'后天'" :value="1" />
                  </el-select>
                </div>
              </div>
            </div>
          </div>

          <!-- 操作按钮 -->
          <div class="action-buttons">
            <el-button size="small" @click="cancelPublish(tab)">取消</el-button>
            <el-button
              size="small"
              type="primary"
              @click="confirmPublish(tab)"
              :loading="tab.publishing || false"
            >
              {{ tab.publishing ? '发布中...' : '发布' }}
            </el-button>
          </div>
        </div>
      </div>
    </div>

    <!-- 短信验证码输入弹窗 -->
    <el-dialog
      v-model="verifyDialogVisible"
      title="安全验证"
      width="460px"
      class="verify-dialog"
      :close-on-click-modal="false"
      @opened="focusVerifyInput"
      @update:model-value="handleVerifyVisibleChange"
    >
      <div v-if="verifyRequest" class="verify-dialog-content">
        <el-alert
          v-if="verifyRequest.error"
          :title="verifyRequest.error"
          type="error"
          :closable="false"
          show-icon
          class="verify-error"
        />
        <p class="verify-tip">{{ verifyRequest.message || '平台要求短信验证，请查看手机短信并输入验证码。' }}</p>
        <div class="verify-meta">
          <span v-if="verifyRequest.platform">平台：{{ verifyRequest.platform }}</span>
          <span v-if="verifyRequest.account_name">账号：{{ verifyRequest.account_name }}</span>
          <span v-if="verifyRequest.title">任务：{{ verifyRequest.title }}</span>
        </div>
        <el-input
          ref="verifyInputRef"
          v-model="verifyCode"
          class="verify-code-input"
          maxlength="8"
          placeholder="请输入短信验证码"
          inputmode="numeric"
          clearable
          @keyup.enter="submitVerifyCode"
        >
          <template #prepend>验证码</template>
        </el-input>
        <p class="verify-hint">验证码提交后会自动填入平台验证窗口并继续发布。</p>
      </div>
      <template #footer>
        <div class="dialog-footer">
          <el-button :loading="verifyResending" @click="resendVerifyCode">重新发送</el-button>
          <el-button @click="dismissVerifyDialog">稍后输入</el-button>
          <el-button
            type="primary"
            :loading="verifySubmitting"
            :disabled="!verifyCode.trim()"
            @click="submitVerifyCode"
          >提交验证</el-button>
        </div>
      </template>
    </el-dialog>
  </div>
</template>

<script setup>
import { ref, reactive, computed, onActivated, onDeactivated, onMounted, onUnmounted } from 'vue'
import { Upload, Plus, Close, Folder, WarningFilled, Check, InfoFilled } from '@element-plus/icons-vue'
import { useRoute } from 'vue-router'
import { useAccountStore } from '@/stores/account'
import { useAppStore } from '@/stores/app'
import {
  normalizePlatformCatalog,
  platformDescMax,
  platformName as catalogPlatformName,
  platformSupports as catalogPlatformSupports,
  platformTagsMax,
  platformTitleMax
} from '@/utils/platformCatalog'
import { materialApi } from '@/api/material'
import { publishApi } from '@/api/publish'
import { API_BASE, authHeaders } from '@/config'

// API base URL
const apiBaseUrl = API_BASE

// Authorization headers
const uploadHeaders = computed(() => authHeaders())

// 当前激活的tab
const activeTab = ref('tab1')

// tab计数器
let tabCounter = 1

// 获取应用状态管理
const appStore = useAppStore()

// ---- 从其他页面带入文案预填（内容生成→一键去发布）----
const route = useRoute()

// 按后端平台目录下发的标题限制裁剪，避免前端再维护一份规则。
function fitTitle(text, platformKey) {
  const max = platformTitleMax(platforms.value, platformKey)
  const value = String(text || '').trim()
  if (value.length <= max) return value
  return value.slice(0, max)
}

// 标题输入框的字数上限随平台变化
function titleMaxLength(tab) {
  return platformTitleMax(platforms.value, tab?.selectedPlatform)
}

function descriptionMaxLength(tab) {
  return platformDescMax(platforms.value, tab?.selectedPlatform)
}

function topicLimit(tab) {
  return platformTagsMax(platforms.value, tab?.selectedPlatform)
}

function applyRoutePrefill() {
  const q = route.query
  if (q.title || q.body) {
    const tab = tabs[0] || (tabs[0] = makeNewTab())
    // 先解析平台，才能按该平台的标题上限裁剪标题
    if (q.platform) {
      const p = platforms.value.find(p => p.name === q.platform)
      if (p) {
        tab.selectedPlatform = p.key
        handlePlatformChange(tab)
      }
    }
    // 标题与正文分开承载：正文再长也不会撑爆标题字数上限
    if (q.title) tab.title = fitTitle(q.title, tab.selectedPlatform)
    if (q.body) tab.desc = String(q.body)
    if (q.tags) tab.selectedTopics = String(q.tags).split(',').map(t => t.trim()).filter(Boolean)
  }
}

// 上传相关状态
const uploadOptionsVisible = ref(false)
const localUploadVisible = ref(false)
const materialLibraryVisible = ref(false)
const currentUploadTab = ref(null)
const uploadAccept = computed(() => (
  currentUploadTab.value?.contentType === 'image-text' ? 'image/*' : 'video/*'
))
const selectedMaterials = ref([])
const materials = computed(() => appStore.materials)

// 批量发布相关状态
const batchPublishing = ref(false)

// 平台列表 - 对应后端type字段
const platforms = ref([])
let platformLoadPromise = null

async function loadPlatforms() {
  if (platforms.value.length) return platforms.value
  if (platformLoadPromise) return platformLoadPromise
  platformLoadPromise = publishApi.getPlatforms()
    .then(response => {
      platforms.value = normalizePlatformCatalog(response.data?.items)
      return platforms.value
    })
    .catch(error => {
      console.error('加载平台能力失败:', error)
      platforms.value = []
      return platforms.value
    })
    .finally(() => {
      platformLoadPromise = null
    })
  return platformLoadPromise
}

function supportsImageText(platformKey) {
  return catalogPlatformSupports(platforms.value, platformKey, 'supportsImageText')
}

function platformName(platformKey) {
  return catalogPlatformName(platforms.value, platformKey)
}

function platformSupports(platformKey, capability) {
  return catalogPlatformSupports(platforms.value, platformKey, capability)
}

function handlePlatformChange(tab) {
  if (!tab) return
  if (!supportsImageText(tab.selectedPlatform)) tab.contentType = 'video'
  if (!platformSupports(tab.selectedPlatform, 'supportsDraft')) tab.isDraft = false
  if (!platformSupports(tab.selectedPlatform, 'supportsTimer')) tab.scheduleEnabled = false
  tab.desc = String(tab.desc || '').slice(0, descriptionMaxLength(tab))
  tab.selectedTopics = (tab.selectedTopics || []).slice(0, topicLimit(tab))
}

// 当前标签页是否处于图文模式
function isImageText(tab) {
  return Boolean(tab) && tab.contentType === 'image-text' && supportsImageText(tab.selectedPlatform)
}

const defaultTabInit = {
  name: 'tab1',
  label: '发布1',
  fileList: [], // 后端返回的文件名列表
  displayFileList: [], // 用于显示的文件列表
  selectedAccounts: [], // 选中的账号ID列表
  selectedPlatform: 1, // 选中的平台（单选）
  contentType: 'video', // 平台能力允许时可切换为 image-text
  title: '',
  desc: '', // 正文描述（与标题分开，避免 AI 长文案撑爆标题上限）
  productLink: '', // 商品链接
  productTitle: '', // 商品名称
  selectedTopics: [], // 话题列表（不带#号）
  topicStats: {}, // 平台返回的话题播放量，仅用于界面展示
  scheduleEnabled: false, // 定时发布开关
  videosPerDay: 1, // 每天发布视频数量
  dailyTimes: ['10:00'], // 每天发布时间点列表
  startDays: 0, // 从今天开始计算的发布天数，0表示明天，1表示后天
  publishStatus: null, // 发布状态，包含message和type
  publishing: false, // 发布状态，用于控制按钮loading效果
  isDraft: false, // 是否保存为草稿，仅视频号平台可见
  isOriginal: false // 是否标记为原创
}

// helper to create a fresh deep-copied tab from defaultTabInit
const makeNewTab = () => {
  // prefer structuredClone when available (newer browsers/node), fallback to JSON
  try {
    return typeof structuredClone === 'function' ? structuredClone(defaultTabInit) : JSON.parse(JSON.stringify(defaultTabInit))
  } catch (e) {
    return JSON.parse(JSON.stringify(defaultTabInit))
  }
}

// tab页数据 - 默认只有一个tab (use deep copy to avoid shared refs)
const tabs = reactive([
  makeNewTab()
])

// 账号相关状态
const accountDialogVisible = ref(false)
const tempSelectedAccounts = ref([])
const currentTab = ref(null)

// 获取账号状态管理
const accountStore = useAccountStore()

// 根据选择的平台获取可用账号列表
const availableAccounts = computed(() => {
  return accountStore.accounts
})

// 账号选择弹窗：平台筛选与批量选择
const dialogPlatformFilter = ref('全部')
const dialogPlatformOptions = computed(() => {
  const order = ['抖音', '快手', '视频号', '小红书', '微博', '百家号', '虎扑', 'YouTube', 'TikTok', '支付宝生活号']
  const present = [...new Set(accountStore.accounts.map(acc => acc.platform))]
  return order.filter(p => present.includes(p)).concat(present.filter(p => !order.includes(p)))
})
const filteredDialogAccounts = computed(() => {
  if (dialogPlatformFilter.value === '全部') return availableAccounts.value
  return availableAccounts.value.filter(acc => acc.platform === dialogPlatformFilter.value)
})
const selectAllFiltered = () => {
  const ids = filteredDialogAccounts.value.map(acc => acc.id)
  const merged = new Set([...tempSelectedAccounts.value, ...ids])
  tempSelectedAccounts.value = [...merged]
}
const clearFiltered = () => {
  const ids = new Set(filteredDialogAccounts.value.map(acc => acc.id))
  tempSelectedAccounts.value = tempSelectedAccounts.value.filter(id => !ids.has(id))
}

// 话题相关状态
const topicDialogVisible = ref(false)
const customTopic = ref('')
const douyinTopicResults = ref([])
const douyinTopicsLoading = ref(false)
const douyinTopicError = ref('')
const douyinTopicSearched = ref(false)
let douyinTopicSearchTimer = null
let douyinTopicSearchRequest = 0

const isDouyinTopicTab = computed(() => Number(currentTab.value?.selectedPlatform) === 3)

// 推荐话题列表
const recommendedTopics = [
  '游戏', '电影', '音乐', '美食', '旅行', '文化',
  '科技', '生活', '娱乐', '体育', '教育', '艺术',
  '健康', '时尚', '美妆', '摄影', '宠物', '汽车'
]

function normalizeTopicName(value) {
  return String(value || '').replace(/^#+/, '').trim()
}

function formatTopicPlayCount(value) {
  const count = Number(value)
  if (!Number.isFinite(count) || count < 0) return '0'
  const compact = (number) => String(Math.round(number * 10) / 10)
  if (count >= 1000000000000) return `${compact(count / 1000000000000)}万亿`
  if (count >= 100000000) return `${compact(count / 100000000)}亿`
  if (count >= 10000) return `${compact(count / 10000)}万`
  return Math.round(count).toLocaleString('zh-CN')
}

function topicPlayText(tab, topic) {
  if (Number(tab?.selectedPlatform) !== 3) return ''
  const count = tab?.topicStats?.[topic]
  if (count === undefined || count === null) return ''
  return `${formatTopicPlayCount(count)}次播放`
}

function rememberTopicStat(tab, name, viewCount) {
  if (!tab || !name) return
  if (!tab.topicStats || typeof tab.topicStats !== 'object') tab.topicStats = {}
  tab.topicStats[name] = Number(viewCount) || 0
}

function selectedDouyinAccount(tab) {
  const selectedIds = new Set((tab?.selectedAccounts || []).map(id => String(id)))
  const douyinAccounts = accountStore.accounts.filter(account => account.platform === '抖音')
  return douyinAccounts.find(account => selectedIds.has(String(account.id)))
    || douyinAccounts.find(account => account.status === '正常')
    || douyinAccounts[0]
    || null
}

function stopDouyinTopicSearch() {
  douyinTopicSearchRequest += 1
  if (douyinTopicSearchTimer) {
    clearTimeout(douyinTopicSearchTimer)
    douyinTopicSearchTimer = null
  }
}

async function loadDouyinTopics(keyword, requestId) {
  if (!isDouyinTopicTab.value || requestId !== douyinTopicSearchRequest) return
  douyinTopicsLoading.value = true
  douyinTopicError.value = ''
  try {
    const response = await publishApi.searchDouyinTopics(
      keyword,
      selectedDouyinAccount(currentTab.value)?.id,
    )
    if (requestId !== douyinTopicSearchRequest) return
    douyinTopicResults.value = response.data?.items || []
    douyinTopicSearched.value = true
  } catch (error) {
    if (requestId !== douyinTopicSearchRequest) return
    douyinTopicResults.value = []
    douyinTopicSearched.value = true
    douyinTopicError.value = error.response?.data?.msg || error.message || '抖音话题查询失败'
  } finally {
    if (requestId === douyinTopicSearchRequest) douyinTopicsLoading.value = false
  }
}

function scheduleDouyinTopicSearch() {
  if (!isDouyinTopicTab.value) return
  stopDouyinTopicSearch()
  const keyword = normalizeTopicName(customTopic.value)
  douyinTopicResults.value = []
  douyinTopicError.value = ''
  douyinTopicSearched.value = false
  if (!keyword) {
    douyinTopicsLoading.value = false
    return
  }
  const requestId = douyinTopicSearchRequest
  douyinTopicSearchTimer = setTimeout(() => {
    douyinTopicSearchTimer = null
    loadDouyinTopics(keyword, requestId)
  }, 450)
}

function handleTopicDialogClosed() {
  stopDouyinTopicSearch()
  douyinTopicsLoading.value = false
  douyinTopicResults.value = []
  douyinTopicError.value = ''
  douyinTopicSearched.value = false
  customTopic.value = ''
}

// 添加新tab
const addTab = () => {
  tabCounter++
  const newTab = makeNewTab()
  newTab.name = `tab${tabCounter}`
  newTab.label = `发布${tabCounter}`
  tabs.push(newTab)
  activeTab.value = newTab.name
}

// 删除tab
const removeTab = (tabName) => {
  const index = tabs.findIndex(tab => tab.name === tabName)
  if (index > -1) {
    tabs.splice(index, 1)
    // 如果删除的是当前激活的tab，切换到第一个tab
    if (activeTab.value === tabName && tabs.length > 0) {
      activeTab.value = tabs[0].name
    }
  }
}

// 处理文件上传成功
const handleUploadSuccess = (response, file, tab) => {
  if (response.code === 200) {
    // 获取文件路径
    const filePath = response.data.path || response.data
    // 从路径中提取文件名
    const filename = filePath.split('/').pop()
    
    // 保存文件信息到fileList，包含文件路径和其他信息
    const fileInfo = {
      name: file.name,
      url: materialApi.getMaterialPreviewUrl(filename), // 使用getMaterialPreviewUrl生成预览URL
      path: filePath,
      size: file.size,
      type: file.type
    }
    
    // 添加到文件列表
    tab.fileList.push(fileInfo)
    
    // 更新显示列表
    tab.displayFileList = [...tab.fileList.map(item => ({
      name: item.name,
      url: item.url
    }))]
    
    ElMessage.success('文件上传成功')
  } else {
    ElMessage.error(response.msg || '上传失败')
  }
}

// 处理文件上传失败
const handleUploadError = (_error) => {
  ElMessage.error('文件上传失败')
}

// 删除已上传文件
const removeFile = (tab, index) => {
  // 从文件列表中删除
  tab.fileList.splice(index, 1)
  
  // 更新显示列表
  tab.displayFileList = [...tab.fileList.map(item => ({
    name: item.name,
    url: item.url
  }))]
  
  ElMessage.success('文件删除成功')
}

// 话题相关方法
// 打开添加话题弹窗
const openTopicDialog = (tab) => {
  stopDouyinTopicSearch()
  currentTab.value = tab
  customTopic.value = ''
  douyinTopicsLoading.value = false
  douyinTopicResults.value = []
  douyinTopicError.value = ''
  douyinTopicSearched.value = false
  topicDialogVisible.value = true
}

// 添加自定义话题
const addCustomTopic = () => {
  const topic = normalizeTopicName(customTopic.value)
  if (!topic) {
    ElMessage.warning('请输入话题内容')
    return
  }
  if (currentTab.value && !currentTab.value.selectedTopics.includes(topic)) {
    if (currentTab.value.selectedTopics.length >= topicLimit(currentTab.value)) {
      ElMessage.warning(`当前平台最多添加 ${topicLimit(currentTab.value)} 个话题`)
      return
    }
    currentTab.value.selectedTopics.push(topic)
    const matchedTopic = douyinTopicResults.value.find(item => item.name === topic)
    if (matchedTopic) rememberTopicStat(currentTab.value, topic, matchedTopic.viewCount)
    stopDouyinTopicSearch()
    customTopic.value = ''
    ElMessage.success('话题添加成功')
  } else {
    ElMessage.warning('话题已存在')
  }
}

// 选择抖音官方联想话题，并保存该话题的播放量
const toggleDouyinTopic = (item) => {
  if (!currentTab.value || !item?.name) return
  const topic = normalizeTopicName(item.name)
  if (!topic) return
  const index = currentTab.value.selectedTopics.indexOf(topic)
  if (index > -1) {
    currentTab.value.selectedTopics.splice(index, 1)
    if (currentTab.value.topicStats) delete currentTab.value.topicStats[topic]
    return
  }
  if (currentTab.value.selectedTopics.length >= topicLimit(currentTab.value)) {
    ElMessage.warning(`当前平台最多添加 ${topicLimit(currentTab.value)} 个话题`)
    return
  }
  currentTab.value.selectedTopics.push(topic)
  rememberTopicStat(currentTab.value, topic, item.viewCount)
}

// 切换推荐话题
const toggleRecommendedTopic = (topic) => {
  if (!currentTab.value) return
  
  const index = currentTab.value.selectedTopics.indexOf(topic)
  if (index > -1) {
    currentTab.value.selectedTopics.splice(index, 1)
    if (currentTab.value.topicStats) delete currentTab.value.topicStats[topic]
  } else {
    if (currentTab.value.selectedTopics.length >= topicLimit(currentTab.value)) {
      ElMessage.warning(`当前平台最多添加 ${topicLimit(currentTab.value)} 个话题`)
      return
    }
    currentTab.value.selectedTopics.push(topic)
  }
}

// 删除话题
const removeTopic = (tab, index) => {
  const topic = tab.selectedTopics[index]
  tab.selectedTopics.splice(index, 1)
  if (topic && tab.topicStats) delete tab.topicStats[topic]
}

// 确认添加话题
const confirmTopicSelection = () => {
  stopDouyinTopicSearch()
  topicDialogVisible.value = false
  customTopic.value = ''
  currentTab.value = null
  ElMessage.success('添加话题完成')
}

// 账号选择相关方法
// 打开账号选择弹窗
const openAccountDialog = (tab) => {
  currentTab.value = tab
  tempSelectedAccounts.value = [...tab.selectedAccounts]
  dialogPlatformFilter.value = '全部'
  accountDialogVisible.value = true
}

// 确认账号选择
const confirmAccountSelection = () => {
  if (currentTab.value) {
    currentTab.value.selectedAccounts = [...tempSelectedAccounts.value]
  }
  accountDialogVisible.value = false
  currentTab.value = null
  ElMessage.success('账号选择完成')
}

// 删除选中的账号
const removeAccount = (tab, index) => {
  tab.selectedAccounts.splice(index, 1)
}

// 获取账号显示名称
const getAccountDisplayName = (accountId) => {
  const account = accountStore.accounts.find(acc => acc.id === accountId)
  return account ? account.name : accountId
}

// 取消发布
const cancelPublish = (_tab) => {
  ElMessage.info('已取消发布')
}

// 确认发布
const confirmPublish = async (tab) => {
  // 防止重复点击
  if (tab.publishing) {
    throw new Error('正在发布中，请稍候...')
  }

  tab.publishing = true // 设置发布状态为进行中

  // 数据验证
  if (tab.fileList.length === 0) {
    const message = tab.contentType === 'image-text' ? '请先上传图文图片' : '请先上传视频文件'
    ElMessage.error(message)
    tab.publishing = false
    throw new Error(message)
  }
  if (!tab.title.trim()) {
    ElMessage.error('请输入标题')
    tab.publishing = false
    throw new Error('请输入标题')
  }
  if (!tab.selectedPlatform) {
    ElMessage.error('请选择发布平台')
    tab.publishing = false
    throw new Error('请选择发布平台')
  }
  if (tab.selectedAccounts.length === 0) {
    ElMessage.error('请选择发布账号')
    tab.publishing = false
    throw new Error('请选择发布账号')
  }

  // 构造发布数据，符合后端API格式
  const publishData = {
    type: tab.selectedPlatform,
    title: tab.title,
    desc: (tab.desc || '').trim(), // 正文描述，与标题分开传递
    tags: tab.selectedTopics, // 不带#号的话题列表
    fileList: tab.fileList.map(file => file.path), // 只发送文件路径
    accountList: tab.selectedAccounts.map(accountId => {
      const account = accountStore.accounts.find(acc => acc.id === accountId)
      return account ? account.filePath : accountId
    }), // 发送账号的文件路径
    enableTimer: tab.scheduleEnabled ? 1 : 0,
    videosPerDay: tab.scheduleEnabled ? tab.videosPerDay || 1 : 1,
    dailyTimes: tab.scheduleEnabled ? tab.dailyTimes || ['10:00'] : ['10:00'],
    startDays: tab.scheduleEnabled ? tab.startDays || 0 : 0,
    category: tab.isOriginal ? 1 : 0, // 1表示原创，0表示非原创
    productLink: tab.productLink.trim() || '',
    productTitle: tab.productTitle.trim() || '',
    isDraft: tab.isDraft,
    contentType: isImageText(tab) ? tab.contentType : 'video'
  }

  // 调用后端发布API（使用统一的http封装）
  try {
    const check = await publishApi.checkCompliance(publishData)
    if (check.data && !check.data.passed) {
      const errors = (check.data.errors || []).join('；')
      tab.publishStatus = { message: '检查未通过：' + errors, type: 'error' }
      ElMessage.error('发布前检查未通过：' + errors)
      tab.publishing = false
      return
    }
    if (check.data && check.data.warnings && check.data.warnings.length) {
      ElMessage.warning(check.data.warnings.join('；'))
    }
    const submitted = await publishApi.submit(publishData)
    const requiresReview = Boolean(submitted?.data?.reviewRequired)
    tab.publishStatus = {
      message: requiresReview
        ? '已提交审核，通过后才会进入发布队列'
        : '已加入发布队列，可在「发布记录」查看进度',
      type: 'success'
    }
    // 清空当前tab的数据
    tab.fileList = []
    tab.displayFileList = []
    tab.title = ''
    tab.desc = ''
    tab.selectedTopics = []
    tab.topicStats = {}
    tab.selectedAccounts = []
    tab.scheduleEnabled = false
  } catch (error) {
    console.error('发布错误:', error)
    tab.publishStatus = {
      message: `发布失败：${error.message || '请检查网络连接'}`,
      type: 'error'
    }
    throw error
  } finally {
    tab.publishing = false
  }
}

// 显示上传选项
const showUploadOptions = (tab) => {
  currentUploadTab.value = tab
  uploadOptionsVisible.value = true
}

// 选择本地上传
const selectLocalUpload = () => {
  uploadOptionsVisible.value = false
  localUploadVisible.value = true
}

// 选择素材库
const selectMaterialLibrary = async () => {
  uploadOptionsVisible.value = false
  
  // 如果素材库为空，先获取素材数据
  if (materials.value.length === 0) {
    try {
      const response = await materialApi.getAllMaterials()
      if (response.code === 200) {
        appStore.setMaterials(response.data)
      } else {
        ElMessage.error('获取素材列表失败')
        return
      }
    } catch (error) {
      console.error('获取素材列表出错:', error)
      ElMessage.error('获取素材列表失败')
      return
    }
  }
  
  selectedMaterials.value = []
  materialLibraryVisible.value = true
}

// 确认素材选择
const confirmMaterialSelection = () => {
  if (selectedMaterials.value.length === 0) {
    ElMessage.warning('请选择至少一个素材')
    return
  }
  
  if (currentUploadTab.value) {
    // 将选中的素材添加到当前tab的文件列表
    selectedMaterials.value.forEach(materialId => {
      const material = materials.value.find(m => m.id === materialId)
      if (material) {
        const fileInfo = {
          name: material.filename,
          url: materialApi.getMaterialPreviewUrl(material.file_path.split('/').pop()),
          path: material.file_path,
          size: material.filesize * 1024 * 1024, // 转换为字节
          type: 'video/mp4'
        }
        
        // 检查是否已存在相同文件
        const exists = currentUploadTab.value.fileList.some(file => file.path === fileInfo.path)
        if (!exists) {
          currentUploadTab.value.fileList.push(fileInfo)
        }
      }
    })
    
    // 更新显示列表
    currentUploadTab.value.displayFileList = [...currentUploadTab.value.fileList.map(item => ({
      name: item.name,
      url: item.url
    }))]
  }
  
  const addedCount = selectedMaterials.value.length
  materialLibraryVisible.value = false
  selectedMaterials.value = []
  currentUploadTab.value = null
  ElMessage.success(`已添加 ${addedCount} 个素材`)
}

// 批量发布对话框状态
const batchPublishDialogVisible = ref(false)
const currentPublishingTab = ref(null)
const publishProgress = ref(0)
const publishResults = ref([])
const isCancelled = ref(false)

// 取消批量发布
const cancelBatchPublish = () => {
  isCancelled.value = true
  ElMessage.info('正在取消发布...')
}

// 批量发布方法
const batchPublish = async () => {
  if (batchPublishing.value) return
  
  batchPublishing.value = true
  currentPublishingTab.value = null
  publishProgress.value = 0
  publishResults.value = []
  isCancelled.value = false
  batchPublishDialogVisible.value = true
  
  try {
    for (let i = 0; i < tabs.length; i++) {
      if (isCancelled.value) {
        publishResults.value.push({
          label: tabs[i].label,
          status: 'cancelled',
          message: '已取消'
        })
        continue
      }

      const tab = tabs[i]
      currentPublishingTab.value = tab
      publishProgress.value = Math.floor((i / tabs.length) * 100)
      
      try {
        await confirmPublish(tab)
        publishResults.value.push({
          label: tab.label,
          status: 'success',
          message: '已加入发布队列'
        })
      } catch (error) {
        publishResults.value.push({
          label: tab.label,
          status: 'error',
          message: error.message
        })
        // 不立即返回，继续显示发布结果
      }
    }
    
    publishProgress.value = 100
    
    // 统计发布结果
    const successCount = publishResults.value.filter(r => r.status === 'success').length
    const failCount = publishResults.value.filter(r => r.status === 'error').length
    const cancelCount = publishResults.value.filter(r => r.status === 'cancelled').length
    
    if (isCancelled.value) {
      ElMessage.warning(`发布已取消：${successCount}个成功，${failCount}个失败，${cancelCount}个未执行`)
    } else if (failCount > 0) {
      ElMessage.error(`发布完成：${successCount}个成功，${failCount}个失败`)
    } else {
      ElMessage.success('所有 Tab 已加入发布队列')
      setTimeout(() => {
        batchPublishDialogVisible.value = false
      }, 1000)
    }
    
  } catch (error) {
    console.error('批量发布出错:', error)
    ElMessage.error('批量发布出错，请重试')
  } finally {
    batchPublishing.value = false
    isCancelled.value = false
  }
}

// ---- 短信验证码弹窗 ----
const verifyDialogVisible = ref(false)
const verifyRequest = ref(null)
const verifyCode = ref('')
const verifySubmitting = ref(false)
const verifyResending = ref(false)
const verifyInputRef = ref(null)
const dismissedVerifyId = ref('')
let verifyPollTimer = null
let verifyPollingActive = false
// 没有待验证任务时用低频轮询（10s），有任务时切回高频（3s），
// 避免在没有任何验证码待处理时也持续高频请求后端。
const VERIFY_POLL_FAST = 3000
const VERIFY_POLL_SLOW = 10000

const scheduleVerifyPoll = () => {
  if (verifyPollTimer) clearInterval(verifyPollTimer)
  if (!verifyPollingActive) return
  const interval = verifyRequest.value ? VERIFY_POLL_FAST : VERIFY_POLL_SLOW
  verifyPollTimer = setInterval(fetchPendingVerify, interval)
}

const focusVerifyInput = () => {
  setTimeout(() => verifyInputRef.value?.focus?.(), 100)
}

const handleVerifyVisibleChange = (visible) => {
  verifyDialogVisible.value = visible
  if (!visible && verifyRequest.value && !verifySubmitting.value) {
    dismissedVerifyId.value = verifyRequest.value.id
  }
}

const dismissVerifyDialog = () => {
  if (verifyRequest.value) {
    dismissedVerifyId.value = verifyRequest.value.id
  }
  verifyDialogVisible.value = false
}

const openVerifyDialog = () => {
  dismissedVerifyId.value = ''
  verifyDialogVisible.value = true
  focusVerifyInput()
}

const fetchPendingVerify = async () => {
  try {
    const res = await publishApi.getPendingVerify()
    const pending = res.data || null
    if (!pending) {
      verifyRequest.value = null
      if (verifyDialogVisible.value) verifyDialogVisible.value = false
      scheduleVerifyPoll()
      return
    }

    const previous = verifyRequest.value
    const isNew = !previous || previous.id !== pending.id
    const errorChanged = Boolean(pending.error) && pending.error !== (previous && previous.error)
    verifyRequest.value = pending
    scheduleVerifyPoll()

    if (isNew || errorChanged) {
      dismissedVerifyId.value = ''
      verifyCode.value = ''
      verifyDialogVisible.value = true
      if (pending.error) ElMessage.error(pending.error)
    } else if (!verifyDialogVisible.value && dismissedVerifyId.value !== pending.id) {
      verifyDialogVisible.value = true
    }
  } catch (error) {
    // 后端未启动或接口不可用时保持静默，避免轮询反复弹错
  }
}

const submitVerifyCode = async () => {
  if (!verifyRequest.value || verifySubmitting.value) return
  const code = verifyCode.value.trim()
  if (!/^\d{4,8}$/.test(code)) {
    ElMessage.warning('请输入 4-8 位数字验证码')
    return
  }

  verifySubmitting.value = true
  try {
    await publishApi.submitVerify(verifyRequest.value.id, code)
    ElMessage.success('验证码已提交，发布任务将继续')
    verifyDialogVisible.value = false
    verifyRequest.value = null
    verifyCode.value = ''
    setTimeout(fetchPendingVerify, 2500)
  } catch (error) {
    console.error('验证码提交失败:', error)
  } finally {
    verifySubmitting.value = false
  }
}

const resendVerifyCode = async () => {
  if (!verifyRequest.value || verifyResending.value) return
  verifyResending.value = true
  try {
    await publishApi.resendVerify(verifyRequest.value.id)
    ElMessage.success('已请求重新发送验证码，请稍候查收短信')
  } catch (error) {
    console.error('重新发送验证码失败:', error)
  } finally {
    verifyResending.value = false
  }
}

const stopVerifyPoll = () => {
  verifyPollingActive = false
  if (verifyPollTimer) {
    clearInterval(verifyPollTimer)
    verifyPollTimer = null
  }
}

const startVerifyPoll = () => {
  verifyPollingActive = true
  if (verifyPollTimer) return
  fetchPendingVerify()
  scheduleVerifyPoll()
}

onMounted(async () => {
  startVerifyPoll()
  await loadPlatforms()
  applyRoutePrefill()
})
onActivated(async () => {
  startVerifyPoll()
  await loadPlatforms()
  applyRoutePrefill()
})
onDeactivated(() => {
  stopVerifyPoll()
  stopDouyinTopicSearch()
})
onUnmounted(() => {
  stopVerifyPoll()
  stopDouyinTopicSearch()
})
</script>

<style lang="scss" scoped>
@use '@/styles/variables.scss' as *;

.publish-center {
  display: flex;
  flex-direction: column;
  min-height: 100%;
  padding-bottom: 32px;
  
  // Tab管理区域
  .tab-management {
    overflow: hidden;
    background-color: $paper;
    border: 1px solid $border-lighter;
    border-radius: 14px;
    box-shadow: none;
    margin-bottom: 16px;
    padding: 0 20px;
    
    .tab-header {
      display: flex;
      align-items: center;
      gap: 12px;
      min-height: 56px;
      
      .tab-list {
        display: flex;
        flex-wrap: nowrap;
        gap: 4px;
        flex: 1;
        min-width: 0;
        overflow-x: auto;
        scrollbar-width: none;

        &::-webkit-scrollbar {
          display: none;
        }
        
        .tab-item {
           display: flex;
           align-items: center;
           gap: 6px;
           flex: none;
           padding: 0 12px;
           background-color: transparent;
           border: 0;
           border-bottom: 2px solid transparent;
           border-radius: 0;
           cursor: pointer;
           transition: color $duration-base $ease-out, background-color $duration-base $ease-out,
             border-color $duration-base $ease-out;
           font-size: 14px;
           height: 56px;
           color: $text-secondary;
           white-space: nowrap;
           
           &:hover {
             color: $text-primary;
             background-color: $bg-color-raised;
           }
           
           &.active {
             background-color: transparent;
             border-bottom-color: $primary-color;
             color: $text-primary;
             
             .close-icon {
               color: $text-secondary;
               
               &:hover {
                 color: $text-primary;
                 background-color: $ink-100;
               }
             }
           }
           
           .close-icon {
             padding: 2px;
             border-radius: 4px;
             cursor: pointer;
             transition: color $duration-base $ease-out, background-color $duration-base $ease-out;
             font-size: 12px;
             
             &:hover {
               background-color: $ink-100;
             }
           }
         }
       }
    }
  }
  
  // 批量发布进度对话框样式
  .publish-progress {
    padding: 20px;
    
    .current-publishing {
      margin: 15px 0;
      text-align: center;
      color: #606266;
    }

    .publish-results {
      margin-top: 20px;
      border-top: 1px solid #EBEEF5;
      padding-top: 15px;
      max-height: 300px;
      overflow-y: auto;

      .result-item {
        display: flex;
        align-items: center;
        padding: 8px 0;
        color: #606266;

        .el-icon {
          margin-right: 8px;
        }

        .label {
          margin-right: 10px;
          font-weight: 500;
        }

        .message {
          color: #909399;
        }

        &.success {
          color: #67C23A;
        }

        &.error {
          color: #F56C6C;
        }

        &.cancelled {
          color: #909399;
        }
      }
    }
  }

  .dialog-footer {
    text-align: right;
  }
  
  // 内容区域
  .publish-content {
    flex: 1;
    background-color: $paper;
    border: 1px solid $border-lighter;
    border-radius: 18px;
    box-shadow: none;
    padding: 28px 32px 0;
    
    .tab-content-wrapper {
      display: flex;
      justify-content: flex-start;
      
      .tab-content {
        width: 100%;
        max-width: 1040px;
        
        h3 {
          font-size: 14px;
          font-weight: 500;
          color: $text-primary;
          margin: 0 0 12px 0;
          line-height: 1.35;

          .section-hint {
            color: $text-secondary;
            font-size: 11px;
            font-weight: 400;
            margin-left: 6px;
          }
        }
        
        .upload-section,
        .account-section,
        .platform-section,
        .title-section,
        .product-section,
        .topic-section,
        .schedule-section {
          margin-bottom: 24px;
        }

        .upload-section,
        .account-section {
          min-height: 168px;
          padding: 20px;
          border: 1px solid $border-lighter;
          border-radius: 14px;
          background: #fbfaf6;
        }

        .product-section {
          .product-name-input,
          .product-link-input {
            margin-bottom: 8px;
          }
        }
        
        .video-upload {
          width: 100%;
          
          :deep(.el-upload-dragger) {
            width: 100%;
            height: 180px;
          }
        }
        
        .account-input {
          max-width: 400px;
        }
        
        .platform-buttons {
          display: flex;
          gap: 10px;
          flex-wrap: wrap;
          
          .platform-btn {
            min-width: 80px;
          }
        }
        
        .title-input {
          max-width: 100%;
        }

        .upload-options {
          display: flex;
          align-items: center;
          gap: 8px;
          flex-wrap: wrap;
        }

        .account-display {
          display: flex;
          flex-direction: column;
          align-items: flex-start;
          gap: 12px;
        }

        .selected-accounts {
          display: flex;
          align-items: center;
          gap: 8px;
          flex-wrap: wrap;
          min-height: 32px;
        }

        .selected-accounts:empty::before {
          color: $text-secondary;
          font-size: 12px;
          content: '尚未选择账号';
        }

        .platform-radios {
          display: flex;
          align-items: center;
          gap: 8px 20px;
          flex-wrap: wrap;
        }

        .content-type-section {
          display: flex;
          align-items: center;
          gap: 12px;
          margin-top: 16px;
          padding-top: 16px;
          border-top: 1px solid $border-lighter;
        }

        .content-type-label,
        .section-note {
          color: $text-secondary;
          font-size: 12px;
        }

        .section-note {
          margin-left: 10px;
          line-height: 1.55;
        }

        .review-section {
          margin-bottom: 8px;
          padding: 16px 0 8px;
          border-top: 1px solid $border-lighter;
        }
        
        .topic-display {
          display: flex;
          flex-direction: column;
          gap: 12px;
          
          .selected-topics {
            display: flex;
            flex-wrap: wrap;
            gap: 8px;
            min-height: 32px;
            
            .topic-tag {
              font-size: 14px;

              .topic-tag-count {
                margin-left: 6px;
                color: $text-secondary;
                font-size: 12px;
              }
            }
          }
          
          .select-topic-btn {
            align-self: flex-start;
          }
        }
        
        .schedule-controls {
          display: flex;
          flex-direction: column;
          gap: 15px;

          .schedule-settings {
            margin-top: 12px;
            padding: 16px;
            border: 1px solid $border-lighter;
            background-color: $bg-color-raised;
            border-radius: 12px;

            .schedule-item {
              display: flex;
              align-items: center;
              margin-bottom: 15px;

              &:last-child {
                margin-bottom: 0;
              }

              .label {
                min-width: 120px;
                margin-right: 10px;
              }

              .el-time-select {
                margin-right: 10px;
              }

              .el-button {
                margin-left: 10px;
              }
            }
          }
        }
        
        .action-buttons {
          display: flex;
          justify-content: flex-end;
          gap: 8px;
          margin: 8px -32px 0;
          padding: 16px 32px 20px;
          border-top: 1px solid $border-lighter;
          background: $paper;
        }

        .draft-section {
          margin: 0 0 8px;

          .draft-checkbox {
            display: block;
            margin: 0;
          }
        }

        .original-section {
          margin: 0 0 8px;

          .original-checkbox {
            display: block;
            margin: 0;
          }
        }
      }
    }
  }

  // 已上传文件列表样式
  .uploaded-files {
    margin-top: 16px;
    
    h4 {
      font-size: 12px;
      font-weight: 500;
      margin-bottom: 8px;
      color: $text-secondary;
    }
    
    .file-list {
      display: flex;
      flex-direction: column;
      gap: 10px;
      
      .file-item {
        display: flex;
        align-items: center;
        padding: 10px 12px;
        border: 1px solid $border-lighter;
        background-color: $paper;
        border-radius: 8px;
        
        .el-link {
          margin-right: 10px;
          max-width: 300px;
          overflow: hidden;
          text-overflow: ellipsis;
          white-space: nowrap;
        }
        
        .file-size {
          color: $text-secondary;
          font-size: 12px;
          margin-right: auto;
        }
      }
    }
  }
  
  // 添加话题弹窗样式
  .topic-dialog {
    .topic-dialog-content {
      .custom-topic-input {
        display: flex;
        gap: 12px;
        margin-bottom: 24px;
        
        .custom-input {
          flex: 1;
        }
      }

      .douyin-topic-results {
        min-height: 192px;

        .topic-results-heading {
          display: flex;
          align-items: baseline;
          justify-content: space-between;
          gap: 12px;
          margin-bottom: 12px;

          h4 {
            margin: 0;
            color: $text-primary;
            font-size: 16px;
            font-weight: 600;
          }

          span {
            color: $text-secondary;
            font-size: 12px;
          }
        }

        .topic-result-list {
          max-height: 320px;
          overflow-y: auto;
          border: 1px solid $border-lighter;
          border-radius: 10px;
        }

        .topic-result-item {
          display: flex;
          align-items: center;
          justify-content: space-between;
          gap: 16px;
          width: 100%;
          min-height: 48px;
          padding: 10px 14px;
          border: 0;
          border-bottom: 1px solid $border-lighter;
          background: $paper;
          color: $text-primary;
          cursor: pointer;
          font: inherit;
          text-align: left;
          transition: background-color $duration-fast $ease-out, color $duration-fast $ease-out;

          &:last-child {
            border-bottom: 0;
          }

          &:hover {
            background: $bg-color-raised;
          }

          &:focus-visible {
            outline: 2px solid $ink-850;
            outline-offset: -2px;
          }

          &.is-selected {
            background: $ink-850;
            color: $paper;

            .topic-result-count {
              color: rgba(255, 255, 255, 0.72);
            }
          }
        }

        .topic-result-name {
          min-width: 0;
          overflow: hidden;
          font-size: 14px;
          font-weight: 500;
          text-overflow: ellipsis;
          white-space: nowrap;
        }

        .topic-result-count {
          flex: none;
          color: $text-secondary;
          font-size: 12px;
        }

        .topic-search-state {
          display: flex;
          align-items: center;
          justify-content: center;
          min-height: 160px;
          padding: 24px;
          border: 1px dashed $border-lighter;
          border-radius: 10px;
          color: $text-secondary;
          font-size: 13px;
          line-height: 1.6;
          text-align: center;

          &.is-error {
            border-color: $danger-color-soft;
            color: $danger-color;
          }
        }
      }
      
      .recommended-topics {
        h4 {
          margin: 0 0 16px 0;
          font-size: 16px;
          font-weight: 500;
          color: #303133;
        }
        
        .topic-grid {
          display: grid;
          grid-template-columns: repeat(auto-fill, minmax(100px, 1fr));
          gap: 12px;
          
          .topic-btn {
            height: 36px;
            font-size: 14px;
            border-radius: 6px;
            min-width: 100px;
            padding: 0 12px;
            white-space: nowrap;
            text-align: center;
            display: flex;
            align-items: center;
            justify-content: center;
            
            &.el-button--primary {
              background-color: $ink-850;
              border-color: $ink-850;
              color: white;
            }
          }
        }
      }
    }
    
    .dialog-footer {
      display: flex;
      justify-content: flex-end;
      gap: 12px;
    }
  }
}

// ---- 验证码提示与弹窗 ----
.verify-pending-banner {
  display: flex;
  align-items: center;
  gap: 10px;
  padding: 12px 16px;
  margin-bottom: 16px;
  background-color: $warning-color-soft;
  border: 1px solid #edd9b5;
  border-radius: 12px;
  color: $warning-color;

  .verify-pending-icon {
    font-size: 18px;
    color: $warning-color;
  }

  .verify-pending-text {
    flex: 1;
    font-size: 14px;
  }
}

.verify-dialog-content {
  .verify-error {
    margin-bottom: 14px;
  }

  .verify-tip {
    margin: 0 0 10px;
    color: $text-primary;
    font-size: 14px;
    line-height: 1.6;
  }

  .verify-meta {
    display: flex;
    flex-wrap: wrap;
    gap: 8px 16px;
    margin-bottom: 16px;
    color: $text-secondary;
    font-size: 13px;
  }

  .verify-code-input {
    width: 100%;
  }

  .verify-hint {
    margin: 10px 0 0;
    color: $text-secondary;
    font-size: 12px;
  }
}

// 账号选择弹窗
.account-dialog-content {
  .account-dialog-toolbar {
    display: flex;
    align-items: center;
    justify-content: space-between;
    flex-wrap: wrap;
    gap: 10px;
    margin-bottom: 12px;

    .account-dialog-actions {
      display: flex;
      gap: 8px;
    }
  }

  .account-list {
    max-height: 320px;
    overflow-y: auto;

    .account-item {
      display: flex;
      width: 100%;
      padding: 4px 0;

      .account-info {
        display: flex;
        align-items: center;
        gap: 8px;

        .account-platform-tag {
          font-size: 12px;
          color: #909399;
          background: #f4f4f5;
          border-radius: 3px;
          padding: 1px 6px;
        }
      }
    }
  }
}

@media (max-width: 900px) {
  .publish-center {
    .tab-management {
      padding-inline: 16px;
    }

    .publish-content {
      padding: 24px 24px 0;

      .tab-content .action-buttons {
        margin-inline: -24px;
        padding-inline: 24px;
      }
    }
  }
}

@media (max-width: 600px) {
  .publish-center {
    padding-bottom: 20px;

    .tab-management {
      padding-inline: 12px;
    }

    .publish-content {
      padding: 18px 16px 0;

      .tab-content {
        .upload-section,
        .account-section {
          min-height: 0;
          padding: 16px;
        }

        .content-type-section {
          align-items: flex-start;
          flex-direction: column;
        }

        .schedule-settings .schedule-item {
          align-items: flex-start;
          flex-direction: column;
          gap: 8px;

          .label {
            min-width: 0;
            margin-right: 0;
          }
        }

        .section-note {
          display: block;
          margin: 8px 0 0;
        }

        .action-buttons {
          margin-inline: -16px;
          padding: 14px 16px 18px;
        }
      }
    }

    .topic-dialog .topic-dialog-content {
      .custom-topic-input {
        align-items: stretch;
        flex-direction: column;
      }

      .douyin-topic-results {
        .topic-results-heading {
          align-items: flex-start;
          flex-direction: column;
          gap: 4px;
        }

        .topic-result-item {
          align-items: flex-start;
          flex-direction: column;
          gap: 4px;
        }
      }
    }
  }
}
</style>
