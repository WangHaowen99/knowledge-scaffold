import { Segmented, Select, Tag } from 'antd';
import { useState } from 'react';
import ManagementTable from './ManagementTable.jsx';
import { formatTime } from '../lib/time.js';
import { ACCESS, ROLE, matches } from './management.js';
import { Heading, Panel, Search } from './Controls.jsx';

const RESULTS = { success: ['成功', 'success'], denied: ['拒绝', 'warning'], error: ['错误', 'error'] };
const OPERATIONS = {
  'management.assignment': '变更知识库授权', 'management.policy': '保存共享策略',
  'management.reduction': '收回超限权限',
  'management.revoke-share': '管理员收回共享',
  'management.role': '管理知识角色', 'management.lookup': '查询个人权限',
  'management.policy-preview': '预览共享影响', 'owner.share': '所有者共享',
  'owner.options': '查看共享选项', 'kb.rename': '修改知识库名称', 'documents.mutable': '核验资料修改权限',
  'management.overview': '查看管理范围', 'management.scope': '变更管理角色',
  'management.grant': '变更阅读权限', 'management.member': '变更成员状态',
  'management.space': '保存建库授权', 'management.group': '变更知识授权组',
  'management.document': '变更文档继承', 'documents.sync': '同步文档信息',
  'documents.check': '核验文档权限', spaces: '查询可建库空间',
  'rest:search': '检索知识库', 'rest:grep': '全文检索', 'rest:me': '查看当前身份',
  'da:kb_search': '检索知识库', 'da:expand': '展开检索结果', gateway: '网关请求',
  session: '登记会话', 'kb.register': '登记知识库', 'kb.remove': '移除知识库',
  'rest:list_kbs': '列出知识库', 'rest:get_kb': '查看知识库', 'rest:create_kb': '创建知识库',
  'rest:patch_kb': '修改知识库', 'rest:delete_kb': '删除知识库', 'rest:list_docs': '列出文档',
  'rest:get_doc': '查看文档', 'rest:upload_doc': '上传文档', 'rest:delete_doc': '删除文档',
  'rest:get_file': '下载文档', 'rest:get_content': '读取正文', 'rest:get_chunks': '查看片段',
};

function operationName({ operation, remove, inherit, summary }) {
  if (operation === 'management.reduction' && summary?.startsWith('角色停用')) return '停用角色收回授权';
  if (operation === 'management.assignment' && remove) return '撤销知识库授权';
  if (operation === 'owner.share' && remove) return '撤回共享';
  if (typeof remove === 'boolean') {
    if (operation === 'management.grant') return remove ? '撤销阅读权限' : '授予阅读权限';
    if (operation === 'management.scope') return remove ? '移除管理角色' : '指派管理角色';
    if (operation === 'management.group') return remove ? '删除知识授权组' : '保存知识授权组';
  }
  if (operation === 'management.document' && typeof inherit === 'boolean') {
    return inherit ? '恢复文档继承' : '断开文档继承';
  }
  if (Object.hasOwn(OPERATIONS, operation)) return OPERATIONS[operation];
  return operation.startsWith('access.') ? '访问鉴权' : operation;
}

function operationDetail(event) {
  if (event.summary) return event.summary;
  if (event.operation === 'management.space' && typeof event.create_all === 'boolean') {
    return event.create_all ? '组织全员' : '限定范围';
  }
  if (Object.hasOwn(ACCESS, event.role)) return ACCESS[event.role];
  if (Object.hasOwn(ROLE, event.role)) return ROLE[event.role];
  return null;
}

function describe(event, names) {
  const target = [
    event.space_id && names.space(event.space_id),
    event.kb_id && names.kb(event.kb_id),
    event.group_id && names.group(event.group_id),
    event.target_user_id && names.user(event.target_user_id),
  ].filter(Boolean);
  const source = event.source === 'owner' ? '所有者共享'
    : event.source === 'admin' || event.operation.startsWith('management.') ? '管理员' : '';
  const actor = names.user(event.user_id);
  return {
    ...event, actor, source, operationLabel: operationName(event), detail: operationDetail(event),
    target: target.join(' · ') || (event.operation.startsWith('management.') ? names.tenant : '—'),
  };
}

export default function Activity({ data, names }) {
  const [search, setSearch] = useState('');
  const [result, setResult] = useState();
  const [category, setCategory] = useState('权限变更');
  const rows = data.events.filter(({ operation }) => {
    const change = operation === 'owner.share' || (operation.startsWith('management.')
      && !['management.overview', 'management.lookup', 'management.policy-preview'].includes(operation));
    return change === (category === '权限变更');
  }).slice(0, 100).map((item, key) => ({ ...describe(item, names), key })).filter((e) =>
    (!result || result === e.result) && matches(search, e.actor, e.operationLabel, e.target, e.detail, e.source));
  const columns = [
    { title: '时间', width: 122, dataIndex: 'created_at', render: formatTime },
    { title: '操作人', dataIndex: 'actor', width: '14%' },
    { title: '操作', width: '18%', render: (_, e) => <>{e.operationLabel}<small>{e.source}</small></> },
    { title: '对象', width: '20%', dataIndex: 'target' },
    { title: '变更内容', render: (_, e) => e.detail || '—' },
    { title: '结果', width: 91, align: 'right', dataIndex: 'result', render: (value) =>
      <Tag color={RESULTS[value]?.[1]}>{RESULTS[value]?.[0] || value}</Tag> },
  ];
  return (
    <>
      <Heading title="操作审计" description={(data.scope === 'space' ? '受管空间' : '当前组织') + '内每类显示最近 100 条记录。'}>
        <Segmented options={['权限变更', '访问记录']} value={category} onChange={setCategory} />
      </Heading>
      <Panel title="操作记录" count={rows.length} tools={<>
        <Select aria-label="按结果筛选" allowClear placeholder="全部结果" style={{ width: 116 }}
          options={Object.entries(RESULTS).map(([value, [label]]) => ({ value, label }))}
          value={result} onChange={setResult} />
        <Search label="搜索成员、操作或对象" value={search} onChange={setSearch} />
      </>}>
        <ManagementTable key={category} columns={columns} dataSource={rows} width={725} empty="暂无匹配的操作记录" />
      </Panel>
    </>
  );
}
