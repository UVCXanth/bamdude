import { useState } from 'react';
import { useMutation, useQuery, useQueryClient } from '@tanstack/react-query';
import { useTranslation } from 'react-i18next';
import { Loader2, Split } from 'lucide-react';
import { api, ApiError, type StlComponent } from '../../api/client';
import { invalidateOrderViews, invalidateProductCatalog, invalidateProductFiles } from '../../utils/queryInvalidation';
import { Button } from '../Button';
import { Modal } from '../Modal';
import { MAX_PARTS, type PartRow } from './assembleForm';
import type { OrderAssembly } from './orderAssembly';

interface Props {
  source: PartRow;
  fileId: number;
  order: OrderAssembly | null;
  parts: PartRow[];
  onClose: () => void;
  onSplit: (parts: PartRow[]) => void;
}

/** Inspect on request. Only the explicit order action writes a kit, before assembly. */
export function SplitStlModal({ source, fileId, order, parts, onClose, onSplit }: Props) {
  const { t } = useTranslation();
  const client = useQueryClient();
  const [edits, setEdits] = useState<Record<number, string>>({});
  const [confirmed, setConfirmed] = useState(false);
  const scan = useQuery({
    queryKey: ['stl-components', fileId],
    queryFn: ({ signal }) => api.inspectStl(fileId, signal),
    retry: false,
    // Keep the exact preview a person is naming. A later opening always reads the file anew.
    staleTime: Infinity,
    gcTime: 0,
  });
  const shells = scan.data?.components ?? [];
  const existing = source.splitNames ?? {};
  const stem = source.name.slice(0, -4).slice(0, 95);
  const names = shells.map(({ index }) => existing[index] ?? edits[index] ?? `${stem} · ${index + 1}`);
  const trimmed = names.map((name) => name.trim().replace(/\s+/g, ' '));
  const known = new Set(parts.filter((part) => part !== source).map((part) => part.name.toLowerCase()));
  const unique = new Set(trimmed.map((name) => name.toLowerCase()));
  const invalid = trimmed.some((name, i) =>
    !name || (existing[shells[i].index] === undefined && /[\\/]/.test(name)) || known.has(name.toLowerCase())) ||
    unique.size !== trimmed.length;
  const tooMany = parts.length - 1 + shells.length > MAX_PARTS;
  const open = shells.some((shell) => !shell.closed);
  const canSplit = shells.length > 1 && !open && !tooMany;
  const save = useMutation({
    retry: false,
    mutationFn: async () => {
      if (!scan.data) throw new Error();
      const { sha256 } = scan.data;
      let ids: number[] | undefined;
      let components: StlComponent[] = shells.map(({ index }, i) => ({ sha256, index, name: trimmed[i] }));
      if (order) {
        if (order.projectId === undefined || source.partId === undefined) throw new Error();
        const result = await api.splitOrderStl(fileId, {
          project_id: order.projectId,
          line_id: order.line.line_id,
          product_id: order.line.product_id,
          part_id: source.partId,
          sha256,
          names: shells.map(({ index }, i) => existing[index] === undefined ? trimmed[i] : null),
        });
        ids = result.part_ids;
        components = result.components;
        if (ids.length !== shells.length || components.length !== shells.length) throw new Error();
      }
      return components.map((component, i) => ({
        ...source,
        name: component.name,
        component,
        ...(ids ? { partId: ids[i] } : {}),
      }));
    },
    onSuccess: onSplit,
    onSettled: () => {
      if (order) {
        invalidateOrderViews(client);
        invalidateProductCatalog(client);
        invalidateProductFiles(client, order.line.product_id);
      }
    },
  });
  return (
    <Modal
      size="xl"
      title={t('fileManager.assemble.split.action')}
      icon={<Split className="h-5 w-5" />}
      onClose={onClose}
      closeDisabled={save.isPending}
      bodyClassName="p-4 space-y-3 text-sm"
      alert={save.isError && (
        <p className="px-4 pb-3 text-sm text-red-300" role="alert">
          {save.error instanceof ApiError && save.error.status === 409
            ? t('fileManager.assemble.split.conflict')
            : t('fileManager.assemble.split.failed')}
        </p>
      )}
      footer={
        <>
          <Button variant="secondary" onClick={onClose} disabled={save.isPending}>{t('common.cancel')}</Button>
          {canSplit && (
            <Button onClick={() => save.mutate()} disabled={save.isPending || invalid || (!!order && !confirmed)}>
              {save.isPending && <Loader2 className="h-4 w-4 animate-spin" />}
              {order ? t('fileManager.assemble.split.kit') : t('fileManager.assemble.split.apply')}
            </Button>
          )}
        </>
      }
    >
      <p className="break-all font-medium text-white">{source.name}</p>
      {scan.isPending && <p role="status">{t('common.loading')}</p>}
      {scan.isError && <p role="alert" className="text-red-300">{t('fileManager.assemble.split.unreadable')}</p>}
      {scan.isSuccess && shells.length < 2 && <p role="status">{t('fileManager.assemble.split.single')}</p>}
      {shells.length > 1 && (
        <>
          <p className="text-bambu-gray-light">{t('fileManager.assemble.split.check')}</p>
          <p className="text-bambu-gray-light">{t('fileManager.assemble.split.separatePlates')}</p>
          {shells.some(({ index }) => existing[index] !== undefined) && (
            <p className="text-bambu-gray-light">{t('fileManager.assemble.split.existingNames')}</p>
          )}
          {open && <p role="alert" className="text-amber-400">{t('fileManager.assemble.split.open')}</p>}
          {tooMany && <p role="alert" className="text-amber-400">{t('prepare.issue.files', { max: MAX_PARTS })}</p>}
          {shells.map((shell, i) => (
            <div key={shell.index} className="flex gap-3 items-center rounded-lg bg-bambu-dark p-2">
              <img className="h-20 w-20 shrink-0 object-contain" src={`data:image/png;base64,${shell.preview}`} alt="" />
              <div className="min-w-0 flex-1 space-y-1">
                <input
                  className="w-full rounded border border-bambu-dark-tertiary bg-bambu-dark-secondary p-2 text-white"
                  aria-label={t('fileManager.assemble.split.name', { n: i + 1 })}
                  maxLength={100}
                  readOnly={existing[shell.index] !== undefined}
                  disabled={save.isPending || !canSplit}
                  value={names[i]}
                  onChange={(event) => {
                    setEdits({ ...edits, [shell.index]: event.target.value });
                    setConfirmed(false);
                    save.reset();
                  }}
                />
                <p className="text-bambu-gray-light">
                  {t('fileManager.assemble.split.dimensions', { size: shell.size.map((v) => +v.toFixed(2)).join(' × ') })}
                </p>
              </div>
            </div>
          ))}
          {canSplit && invalid && <p role="alert" className="text-amber-400">{t('fileManager.assemble.split.invalid')}</p>}
          {canSplit && (order ? (
            <label className="flex items-start gap-2 text-amber-300">
              <input
                type="checkbox" className="mt-1" checked={confirmed} disabled={save.isPending}
                onChange={(event) => setConfirmed(event.target.checked)}
              />
              {t('fileManager.assemble.split.confirm', { order: order.orderCode, per: source.perKit })}
            </label>
          ) : <p className="text-bambu-gray-light">{t('fileManager.assemble.split.library')}</p>)}
        </>
      )}
    </Modal>
  );
}
