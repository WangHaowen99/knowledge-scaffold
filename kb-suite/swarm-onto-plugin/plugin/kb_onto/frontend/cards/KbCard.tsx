// The `kb-card` code block (ontology-agent/v1 §6.1): the agent's text carries only a card reference; the card's
// content and live state come from onto-hub.
import { openPackagePage } from '../hostAdapter';
import type { PackageTarget } from '../hostAdapter';
import { openPackageOfActiveSession } from '../composer/context';
import { baseName, provenanceLabel } from './format';
import { act, actionEnabled, loadEvidence, openEvidence, useCard, useDrawer } from './store';
import { CardErrorView, UnknownCardView, VIEWS } from './views';
import type { ViewProps } from './views';

export interface CardRef {
  card: string;
  type?: string;
}

/** The card reference in a code block; null while the block is still being written or is not one. */
export function parseCardRef(code: string): CardRef | null {
  try {
    const value = JSON.parse(code.trim()) as Partial<CardRef>;
    return typeof value?.card === 'string' && value.card ? { card: value.card, type: value.type } : null;
  } catch {
    return null;
  }
}

function openPackage(target: PackageTarget): void {
  if (target.package_id) openPackagePage(target);
  else void openPackageOfActiveSession(target);
}

/** What a label says for evidence the answer cited only by its ID: the document and page, the rule, the script. */
async function evidenceLabel(id: string): Promise<string> {
  const evidence = await loadEvidence(id);
  if (evidence.kind === 'source') return provenanceLabel({ doc: evidence.doc });
  if (evidence.kind === 'rule') return evidence.title || '';
  if (evidence.kind === 'calc') return baseName(evidence.script?.path);
  return evidence.connector?.name || '';
}

export function KbCard({ cardId }: { cardId: string }) {
  const { card, clock, error } = useCard(cardId);
  const drawer = useDrawer();
  if (!card || !clock) return error ? <CardErrorView message={error.message} /> : null;
  const View = VIEWS[card.type];
  if (!View) return <UnknownCardView />;
  const props: ViewProps<never> = {
    card: card as ViewProps<never>['card'],
    clock,
    act: (actionId, args) => act(cardId, actionId, args),
    enabled: (actionId) => actionEnabled(card, actionId),
    openEvidenceId: drawer?.id ?? null,
    openEvidence,
    openPackage,
    evidenceLabel,
  };
  return <View {...props} />;
}

/** Swarm's Markdown renderer hands the code of a ```kb-card block here. */
export function KbCardBlock({ code }: { code: string; language?: string; streaming?: boolean }) {
  const ref = parseCardRef(code);
  if (!ref) return null;
  return (
    <div className="kbo-root kbo-cardblock not-prose">
      <KbCard cardId={ref.card} />
    </div>
  );
}
