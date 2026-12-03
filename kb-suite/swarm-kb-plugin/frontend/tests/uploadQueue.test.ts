import assert from 'node:assert/strict';
import { test } from 'node:test';
import { checkUpload, UploadCancelled, UploadQueue } from '../src/uploadQueue.ts';

function deferred() {
  let resolve = () => {};
  const promise = new Promise<void>((done) => { resolve = done; });
  return { promise, resolve };
}

test('deleting a folder cancels queued descendants while other folders and knowledge bases continue', async () => {
  const queue = new UploadQueue();
  const selected = queue.add('kb-a', 'folder-a');
  const child = queue.add('kb-a', 'folder-a/child');
  const sibling = queue.add('kb-a', 'folder-ab');
  const otherKb = queue.add('kb-b', 'folder-a');
  const resume = await queue.pause('kb-a', '/folder-a/');
  assert.equal(selected.signal.aborted, true);
  assert.equal(child.signal.aborted, true);
  await assert.rejects(child.run(async () => 'must not send'), UploadCancelled);
  assert.equal(await sibling.run(async () => 'sibling'), 'sibling');
  assert.equal(await otherKb.run(async () => 'other-kb'), 'other-kb');
  resume();
});

test('a slow part does not delay cancellation and no later part or completion is sent', async () => {
  const queue = new UploadQueue();
  const part = deferred();
  const calls = ['part-0'];
  const task = queue.add('kb-a', 'folder-a/child');
  const running = task.run(async (signal) => {
    await part.promise;
    checkUpload(signal);
    calls.push('part-1', 'complete');
  });
  const rejected = assert.rejects(running, UploadCancelled);
  let deleting = false;
  const deletion = queue.pause('kb-a', 'folder-a').then((resume) => {
    deleting = true;
    calls.push('delete');
    return resume;
  });
  await Promise.resolve();
  assert.equal(deleting, true);
  part.resolve();
  await rejected;
  const resume = await deletion;
  assert.deepEqual(calls, ['part-0', 'delete']);
  resume();
});

test('a completion reply after cancellation cannot be shown as a successful upload', async () => {
  const queue = new UploadQueue();
  const completion = deferred();
  const docs: string[] = [];
  const task = queue.add('kb-a', 'folder-a');
  const running = task.run(async (signal) => {
    await completion.promise;
    docs.push('arrived');
    checkUpload(signal);
  });
  const rejected = assert.rejects(running, UploadCancelled);
  const resume = await queue.pause('kb-a', 'folder-a');
  assert.equal(task.signal.aborted, true);
  completion.resolve();
  await rejected;
  assert.deepEqual(docs, ['arrived']);
  resume();
});

test('uploads started during deletion are refused and an explicit later upload is allowed', async () => {
  const queue = new UploadQueue();
  const resume = await queue.pause('kb-a', 'folder-a');
  const blocked = queue.add('kb-a', 'folder-a\\child');
  await assert.rejects(blocked.run(async () => undefined), UploadCancelled);
  resume();
  const allowed = queue.add('kb-a', 'folder-a');
  await allowed.run(async (signal) => { checkUpload(signal); });
});
