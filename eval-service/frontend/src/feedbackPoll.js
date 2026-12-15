export function createFeedbackPoll(refresh) {
  let pending = false;
  return async () => {
    if (pending) return;
    pending = true;
    try {
      await refresh();
    } catch {
      // Keep the previous badge count; the next poll retries.
    } finally {
      pending = false;
    }
  };
}
