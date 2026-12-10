// 对象来源（schema 模式）只在「上传资料」起点选；带示例的项目一律是业务资料，不出这一组
export const objectSourceApplies = (starts) => starts.includes('upload') && !starts.includes('example');

const TABLE_FILE = /\.(xlsx?|xlsm|csv)$/i;
// 对象来源选「数据表」时，没手动指定用途的表格文件按数据表上传
export const defaultPurpose = (name, schemaMode) => (schemaMode === 'schema' && TABLE_FILE.test(name || '') ? 'schema' : 'auto');

// 新建项目请求体（契约 P-02）
export function createBody(s) {
  return {
    name: s.name.trim(),
    goal: s.goal.trim(),
    starting_points: s.starts,
    materials: s.files.filter((f) => f.upload).map((f) => ({
      upload_id: f.upload.upload_id,
      purpose: f.purpose && f.purpose !== 'auto' ? f.purpose : defaultPurpose(f.name, objectSourceApplies(s.starts) ? s.schemaMode : null),
    })),
    industry_packs: s.industries.map((name) => ({ name })),
    system_packs: s.systems.map((name) => ({ name })),
    capabilities: s.caps,
    engine: s.engine,
    build_mode: s.buildMode,
    ...(s.schemaMode && objectSourceApplies(s.starts) ? { schema_mode: s.schemaMode } : {}),
    ...(s.starts.includes('example') ? { example: { id: 'seed_example' } } : {}),
  };
}
