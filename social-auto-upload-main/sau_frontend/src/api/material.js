import { http } from '@/utils/request'
import { API_BASE, withToken } from '@/config'

// 素材管理API
export const materialApi = {
  // 获取所有素材
  getAllMaterials: (params = {}) => {
    return http.get('/getFiles', params)
  },
  
  // 上传素材
  uploadMaterial: (formData, onUploadProgress) => {
    // 使用http.upload方法，它已经配置了正确的Content-Type
    return http.upload('/uploadSave', formData, onUploadProgress)
  },
  
  // 删除素材
  deleteMaterial: (id) => {
    return http.post('/deleteFile', { id })
  },
  
  // 下载素材
  downloadMaterial: (filePath) => {
    return withToken(`${API_BASE}/download/${encodeURIComponent(filePath)}`)
  },
  
  // 获取素材预览URL
  getMaterialPreviewUrl: (filePath) => {
    return withToken(`${API_BASE}/getFile?filename=${encodeURIComponent(filePath)}`)
  }
}
