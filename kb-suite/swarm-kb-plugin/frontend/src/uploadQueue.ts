export class UploadCancelled extends Error {
  constructor() {
    super('已取消上传');
  }
}

function folderPath(path: string): string {
  return path.replace(/\\/g, '/').split('/').filter(Boolean).join('/');
}

function contains(folder: string, target: string): boolean {
  return !folder || target === folder || target.startsWith(`${folder}/`);
}

export function checkUpload(signal?: AbortSignal): void {
  if (signal?.aborted) throw new UploadCancelled();
}

/** Track queued files as well as the request currently reaching the backend. */
export class UploadQueue {
  private tasks = new Set<{
    kbId: string;
    folder: string;
    controller: AbortController;
  }>();
  private blocked = new Set<{ kbId: string; folder: string }>();

  add(kbId: string, folder: string) {
    const task = { kbId, folder: folderPath(folder), controller: new AbortController() };
    if ([...this.blocked].some((scope) => scope.kbId === kbId && contains(scope.folder, task.folder))) {
      task.controller.abort();
    } else {
      this.tasks.add(task);
    }
    return {
      signal: task.controller.signal,
      run: async <T>(operation: (signal: AbortSignal) => Promise<T>): Promise<T> => {
        try {
          checkUpload(task.controller.signal);
          return await operation(task.controller.signal);
        } finally {
          this.tasks.delete(task);
        }
      },
    };
  }

  /** Stop local work immediately; the gateway orders deletion after admitted completions. */
  async pause(kbId: string, folder: string): Promise<() => void> {
    const scope = { kbId, folder: folderPath(folder) };
    this.blocked.add(scope);
    const tasks = [...this.tasks].filter((task) => task.kbId === kbId && contains(scope.folder, task.folder));
    for (const task of tasks) {
      task.controller.abort();
      this.tasks.delete(task);
    }
    return () => { this.blocked.delete(scope); };
  }
}
