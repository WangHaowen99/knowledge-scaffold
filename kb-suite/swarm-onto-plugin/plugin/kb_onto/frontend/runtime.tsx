// Mounted once for the whole Swarm app (the task runtime outlet): hosts the evidence drawer, closes it when the
// conversation changes, and answers page-switch requests from this plugin's frames.
import { useEffect } from 'react';
import { closeEvidence } from './cards/store';
import { EvidenceDrawer } from './drawer/EvidenceDrawer';
import { listenForNavigation } from './navigate';

export function PluginRuntime({ sessionId }: { sessionId?: string | null }) {
  useEffect(() => listenForNavigation(), []);
  useEffect(() => {
    closeEvidence();
  }, [sessionId]);
  return <EvidenceDrawer />;
}
