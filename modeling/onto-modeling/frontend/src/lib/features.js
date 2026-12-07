// 缺少功能声明时默认不开放，兼容尚未返回该字段的服务。
export const pluginDevEnabled = (config) => config?.features?.plugin_dev === true;
