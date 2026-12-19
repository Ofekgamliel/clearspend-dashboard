import type { DisplayIdentityReference, ImportMerchantDecision, StagedFile, StagedImportBatch, StagedMerchant, StagedTransaction } from '../../api/contracts.ts';

export const importSteps = ['File', 'Checks', 'Merchants', 'Reconcile', 'Approve'] as const;
export type DuplicateAction = 'skip' | 'import';

function normalize(value: string): string { return value.normalize('NFKD').toLocaleLowerCase().replace(/[\u0591-\u05c7]/g, '').replace(/[^\p{L}\p{N}]+/gu, ' ').replace(/\b\d+\b/g, ' ').replace(/\s+/g, ' ').trim(); }
export function displayMatchScore(query: string, candidate: string): number {
  const wanted = normalize(query); const existing = normalize(candidate);
  if (!wanted) return 1; if (!existing) return 0; if (wanted === existing) return 100;
  if (wanted.includes(existing) || existing.includes(wanted)) return 80 + Math.min(existing.length, wanted.length) / Math.max(existing.length, wanted.length) * 10;
  const a = new Set(wanted.split(' ')); const b = new Set(existing.split(' ')); const overlap = [...a].filter((item) => b.has(item)).length;
  return overlap ? overlap / a.size * 55 + overlap / b.size * 25 : 0;
}
export function rankedIdentities(query: string, identities: DisplayIdentityReference[]): DisplayIdentityReference[] {
  return rankedIdentityMatches(query, identities).map((entry) => entry.identity);
}
export function rankedIdentityMatches(query: string, identities: DisplayIdentityReference[]): Array<{ identity: DisplayIdentityReference; score: number }> {
  return identities.map((identity) => ({ identity, score: Math.max(displayMatchScore(query, identity.display_name), ...identity.alias_names.map((alias) => displayMatchScore(query, alias))) }))
    .filter((entry) => !query.trim() || entry.score > 0).sort((a, b) => b.score - a.score || b.identity.transactions - a.identity.transactions);
}
export function strongIdentity(query: string, identities: DisplayIdentityReference[]): DisplayIdentityReference | null {
  const [best, runnerUp] = rankedIdentityMatches(query, identities);
  return best && best.score >= 80 && (!runnerUp || best.score - runnerUp.score >= 20) ? best.identity : null;
}
export function initialDecision(merchant: StagedMerchant, identities: DisplayIdentityReference[]): ImportMerchantDecision {
  const suggestion = strongIdentity(merchant.merchant_raw, identities);
  if (suggestion) return linkIdentity(merchant, suggestion);
  return { merchant_normalized: merchant.merchant_normalized, resolution: merchant.provider_category ? 'provider' : 'needs_review', category: merchant.provider_category || 'Needs review', display_name: merchant.display_name || merchant.merchant_raw, canonical_group_id: merchant.canonical_group_id || '', scope: merchant.provider_category ? 'exact' : 'batch' };
}
export function linkIdentity(merchant: StagedMerchant, identity: DisplayIdentityReference, current?: ImportMerchantDecision): ImportMerchantDecision {
  const decision: ImportMerchantDecision = {
    merchant_normalized: merchant.merchant_normalized,
    resolution: 'link', scope: 'exact', suggested_match: !current,
    canonical_group_id: identity.canonical_group_id, display_name: identity.display_name,
    category: identity.category_status === 'unanimous' ? identity.category! : current?.category ?? 'Needs review',
  };
  const option = recurringOption(merchant, decision);
  if (current?.resolution === 'link' && current.canonical_group_id === identity.canonical_group_id) {
    if (current.recurring_membership) decision.recurring_membership = current.recurring_membership;
  } else if (option?.suggested) {
    decision.recurring_membership = { mode: 'suggested', revision: option.revision };
  }
  return decision;
}
export function recurringOption(merchant: StagedMerchant, decision?: ImportMerchantDecision) {
  if (decision?.resolution === 'link' && decision.scope === 'exact') {
    return merchant.recurring_options?.[decision.canonical_group_id];
  }
}
export function needsReconciliation(file: StagedFile): boolean { return file.kind === 'statement' && file.status === 'ready' && ['manual_required', 'mismatch'].includes(file.reconciliation?.status ?? ''); }
export function invalidDecisions(decisions: ImportMerchantDecision[]): ImportMerchantDecision[] { return decisions.filter((item) => !['needs_review', 'exclude'].includes(item.resolution) && (!item.category || item.category === 'Needs review' || (item.resolution === 'link' && !item.canonical_group_id))); }
export function unresolvedDuplicates(batch: StagedImportBatch, decisions: Map<string, DuplicateAction>): StagedTransaction[] { return batch.possible_duplicates.filter((item) => !decisions.has(item.candidate_id ?? '')); }
export function previewRows(batch: StagedImportBatch, decisions: Map<string, ImportMerchantDecision>, duplicates: Map<string, DuplicateAction>): StagedTransaction[] {
  const excluded = new Set([...decisions.values()].filter((item) => item.resolution === 'exclude').map((item) => item.merchant_normalized));
  return [...batch.new_transactions.filter((row) => !excluded.has(row.merchant_normalized)), ...batch.possible_duplicates.filter((row) => duplicates.get(row.candidate_id ?? '') === 'import' && !excluded.has(row.merchant_normalized)).map((row) => ({ ...row, reviewed_new: true }))]
    .sort((a, b) => String(b.billing_date || b.transaction_date || '').localeCompare(String(a.billing_date || a.transaction_date || '')));
}
export function canContinue(step: number, batch: StagedImportBatch | null, merchantDecisions: Map<string, ImportMerchantDecision>, duplicates: Map<string, DuplicateAction>, reconciled: Set<string>): boolean {
  if (!batch || step === 0) return false;
  if (step === 1) return unresolvedDuplicates(batch, duplicates).length === 0;
  if (step === 2) return invalidDecisions([...merchantDecisions.values()]).length === 0;
  if (step === 3) return batch.files.filter(needsReconciliation).every((file) => reconciled.has(file.filename));
  return true;
}
