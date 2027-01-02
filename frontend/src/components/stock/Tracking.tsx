import { useState } from 'react';
import { useTranslation } from 'react-i18next';
import { useQuery, useMutation, useQueryClient } from '@tanstack/react-query';
import { api, type NpBooking, type ParcelTracking } from '../../api/client';
import { useUiPreferences } from '../../hooks/useUiPreferences';
import { formatDateTime, type DateFormat, type TimeFormat } from '../../utils/date';
import { Button } from '../Button';

const statuses: Record<string, string> = {
  '1': 'tracking.created',
  '4': 'tracking.moving',
  '5': 'tracking.moving',
  '6': 'tracking.moving',
  '7': 'tracking.arrived',
  '8': 'tracking.arrived',
  '9': 'tracking.received',
  '10': 'tracking.received',
  '11': 'tracking.received',
  '102': 'tracking.refused',
  '103': 'tracking.refused',
};

export function Tracking({ booking }: { booking: NpBooking }) {
  const { t } = useTranslation();
  const { data: settings } = useUiPreferences();
  const { issue_id: id, operation } = booking;
  const cache = useQueryClient();
  const queryKey = ['np-tracking', id, operation];
  const [input, setInput] = useState<string | null>(null);
  const query = useQuery({
    queryKey,
    queryFn: () => api.parcelTracking(id),
    retry: false,
    gcTime: 0,
    refetchInterval: 60_000,
  });
  const edit = useMutation({
    retry: false,
    mutationFn: (amount: string | null | undefined) => amount === undefined
      ? api.parcelTracking(id, true) : api.parcelExpense(id, operation, amount),
    onSuccess: async (result: ParcelTracking, amount) => {
      await cache.cancelQueries({ queryKey });
      cache.setQueryData(queryKey, result);
      if (amount !== undefined) setInput(null);
    },
  });
  const data = query.data;
  const snapshot = data?.tracking;
  const amount = data?.sender_kopecks;
  const invalid = !!input && (!/^\d+(\.\d{1,2})?$/.test(input) || Number(input) > 10_000_000);

  return <div className="space-y-2 rounded-lg bg-bambu-dark p-3">
    <div className="flex flex-wrap items-center gap-2">
      {snapshot && <span>
        {statuses[snapshot.code] ? t(statuses[snapshot.code]) : snapshot.status}
        {' · '}{formatDateTime(snapshot.checked_at, settings?.time_format as TimeFormat, settings?.date_format as DateFormat)}
      </span>}
      <Button type="button" size="sm" variant="secondary" disabled={edit.isPending}
        onClick={() => edit.mutate(undefined)}>{t('tracking.check')}</Button>
    </div>
    {data && <>
      {snapshot?.carrier_kopecks != null && <p>{t('tracking.carrier')} · ₴{(snapshot.carrier_kopecks / 100).toFixed(2)}</p>}
      {data.estimated_uah != null && <p>{t('tracking.estimate')} ≈ ₴{data.estimated_uah}</p>}
      {data.payer && <p>{t('npOrigin.payer')} · {data.payer === 'ThirdPerson' ? t('tracking.thirdParty') : t('npOrigin.' + data.payer)}</p>}
      <div className="flex flex-wrap items-center gap-2">
        <label>{t('tracking.paid')} ₴ <input className="w-28 rounded border border-bambu-gray/40 bg-bambu-dark p-1"
          inputMode="decimal" autoComplete="off" disabled={edit.isPending} aria-invalid={invalid}
          value={input ?? (amount == null ? '' : (amount / 100).toFixed(2))}
          onChange={e => setInput(e.target.value.replace(',', '.'))} /></label>
        <Button type="button" size="sm" variant="secondary" disabled={input === null || edit.isPending || invalid}
          onClick={() => edit.mutate(input || null)}>{t('npOrigin.save')}</Button>
      </div>
      <p className="text-xs text-bambu-gray">{t('tracking.unknown')}</p>
    </>}
    {(edit.isError || query.isError) && <p role="alert">{t('tracking.error')}</p>}
  </div>;
}
