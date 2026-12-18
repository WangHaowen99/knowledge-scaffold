// 插件中心只使用明确指定且属于当前用户的项目；全局入口保持未选择状态。
export function selectedPluginProject(projects, requested) {
  return projects?.some((project) => project.id === requested) ? requested : null;
}
