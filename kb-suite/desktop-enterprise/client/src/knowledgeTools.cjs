'use strict';

// The bundled agent speaks Streamable HTTP locally. Only the desktop makes
// authenticated requests to the enterprise knowledge plugin.
const KNOWLEDGE_TOOLS_PATH = '/__sidecar/knowledge-tools';
const MAX_REQUEST = 64 * 1024;
const scope = { type: 'string', description: '从本轮 knowledge_bases 复制 scope，不能使用其他轮的值。' };
const offset = { type: 'integer', minimum: 0, description: '从 0 开始，翻页使用返回的 next_offset。' };
const tool = (name, description, properties, required = []) => ({
  name, description,
  inputSchema: { type: 'object', properties: { scope, ...properties }, required: ['scope', ...required],
    additionalProperties: false },
  annotations: { readOnlyHint: true, destructiveHint: false },
});
const tools = [
  tool('list_selected_documents', '分页列出本轮所选知识库或文件夹的文件名、解析状态和可见总数。', {
    offset, limit: { type: 'integer', minimum: 1, maximum: 50 },
    query: { type: 'string', description: '按文件名筛选，留空列出所有文件。' },
  }),
  tool('search_knowledge', '在本轮所选范围检索正文片段和出处，不能用命中条数统计文件。', {
    query: { type: 'string', minLength: 1, maxLength: 2000 },
  }, ['query']),
  tool('read_document', '按顺序阅读本轮文件列表或检索结果中的文档正文分块。', {
    doc_id: { type: 'string', description: '当前范围返回的 doc_id。' },
    offset, limit: { type: 'integer', minimum: 1, maximum: 10 },
  }, ['doc_id']),
];

function validArguments(name, args) {
  const schema = tools.find(item => item.name === name)?.inputSchema;
  if (!schema || !args || typeof args !== 'object' || Array.isArray(args)) return false;
  if (schema.required.some(key => !Object.hasOwn(args, key))) return false;
  return Object.entries(args).every(([key, value]) => {
    if (!Object.hasOwn(schema.properties, key)) return false;
    const rule = schema.properties[key];
    if (rule.type === 'integer') {
      return Number.isSafeInteger(value) && value >= rule.minimum && value <= (rule.maximum ?? 2147483647);
    }
    return typeof value === 'string' && value.trim().length >= (rule.minLength ?? 0) &&
      value.length <= (rule.maxLength ?? 2000);
  });
}

async function dispatch(body, call) {
  const { id, method, params } = body;
  const reply = { jsonrpc: '2.0', id };
  if (method === 'initialize') {
    return { ...reply, result: {
      protocolVersion: '2025-03-26', capabilities: { tools: {} },
      serverInfo: { name: 'kb-service', version: '1.0' },
    } };
  }
  if (method === 'ping') return { ...reply, result: {} };
  if (method === 'tools/list') return { ...reply, result: { tools } };
  if (method !== 'tools/call') return { ...reply, error: { code: -32601, message: 'Unsupported method' } };
  if (!validArguments(params?.name, params?.arguments)) {
    return { ...reply, error: { code: -32602, message: '请检查工具名称和本轮知识库参数。' } };
  }
  try {
    const data = await call(params.name, params.arguments);
    return { ...reply, result: { content: [{ type: 'text', text: JSON.stringify(data) }] } };
  } catch {
    return { ...reply, result: { isError: true, content: [{ type: 'text',
      text: '无法读取本轮所选资料。请重新确认选库范围、文档权限和企业服务状态，勿根据空结果推断。' }] } };
  }
}

async function handleKnowledgeTools(req, res, call) {
  if (req.method !== 'POST') return res.writeHead(405, { Allow: 'POST' }).end();
  try {
    const parts = [];
    let length = 0;
    for await (const chunk of req) {
      length += chunk.length;
      if (length > MAX_REQUEST) return res.writeHead(413).end();
      parts.push(chunk);
    }
    const body = JSON.parse(Buffer.concat(parts).toString('utf8'));
    if (body?.jsonrpc !== '2.0' || typeof body.method !== 'string') return res.writeHead(400).end();
    if (!Object.hasOwn(body, 'id')) return res.writeHead(202).end();
    const reply = await dispatch(body, call);
    if (!res.destroyed) {
      res.writeHead(200, { 'Content-Type': 'application/json', 'Cache-Control': 'no-store' });
      res.end(JSON.stringify(reply));
    }
  } catch {
    if (!res.headersSent && !res.destroyed) res.writeHead(400).end();
  }
}

module.exports = { KNOWLEDGE_TOOLS_PATH, handleKnowledgeTools };
