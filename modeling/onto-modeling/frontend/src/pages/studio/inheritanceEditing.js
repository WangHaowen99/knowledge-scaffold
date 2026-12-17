// Editing affordances follow the platform's existing dependency protection.
export function inheritanceEditing(entry) {
  const readonly = !!entry?.base_protection?.readonly;
  const invalid = entry?.base_protection?.parse_valid === false;
  const paused = !!entry?.write_pause;
  return {
    wholeEntryReadonly: paused || invalid || readonly && entry?.kind !== 'object',
    rawReadonly: paused || invalid || readonly,
    notice: paused
      ? `正在更新公共版本${entry.write_pause.target_version ? '到 ' + entry.write_pause.target_version : ''}，完成或取消本次更新前暂停编辑、草稿和保存。`
      : invalid ? '无法唯一识别继承成员，当前条目只读，不能新增、修改、恢复成员或保存。'
      : !entry?.base_protection ? '' : readonly
      ? entry.kind === 'object'
        ? '公共对象的继承定义只读，可以新增本地属性和关系；原文仅供查看。'
        : '继承扩展模式下，此继承条目只读，不能修改关联。需要修改时，请在场景本体页开启继承定制。'
      : '当前为继承定制，继承成员可修改，但不能删除或改 Key。',
  };
}

export function inheritedRelation(entry, row) {
  if (inheritanceEditing(entry).wholeEntryReadonly) return true;
  return !!entry?.base_protection?.relations?.some((relation) => (
    [row.key, row.name].some((name) => name && (relation[0] === name || relation[2] === name))
  ));
}
