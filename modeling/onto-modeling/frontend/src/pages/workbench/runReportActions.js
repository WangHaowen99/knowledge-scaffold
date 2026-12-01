export async function acknowledgeReport(api, pid, runId) {
  await api.acknowledgeAutobuild(pid, runId);
  const project = await api.project(pid);
  const conversations = await api.conversations(pid);
  return { project, conversation: (conversations.items || []).find((item) => item.kind !== 'autobuild') };
}
