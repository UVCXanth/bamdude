import { useState } from 'react';
import { useTranslation } from 'react-i18next';
import { useQuery, useMutation, useQueryClient } from '@tanstack/react-query';
import { api, ApiError, type ParcelProfile, type ParcelRule } from '../../api/client';
import { useAuth } from '../../contexts/AuthContext';
import { Select } from '../Select';
import { newOperationId } from '../../utils/swapCompatibility';
import { ConfirmModal } from '../ConfirmModal';
import { Button } from '../Button';

const field = 'rounded border border-bambu-gray/40 bg-bambu-dark p-2 text-white';
const blank: ParcelProfile = { name: '', rules: [] };

export function ParcelProfiles({ id, waybill }: { id: number; waybill: string }) {
  const { user, hasPermission } = useAuth();
  const [open, setOpen] = useState(false);
  const [edit, change] = useState<ParcelProfile | null>(null);
  const [selected, setSelected] = useState<string | null>(null);
  const [place, setPlace] = useState('');
  const { t } = useTranslation();
  const client = useQueryClient();
  const queryKey = ['parcel-profiles', user?.id];
  const prefs = useQuery({queryKey, queryFn: api.parcelProfiles, enabled: open && !!user, retry: false, gcTime: 0});
  const [pending, setPending] = useState<ParcelRule | null>(null);
  const [operation, setOperation] = useState('');
  const canPrint = hasPermission('label_jobs:create') && hasPermission('label_devices:read');
  const devices = useQuery({
    queryKey: ['parcel-devices', user?.id], queryFn: api.getLabelDevices,
    enabled: open && canPrint, retry: false, gcTime: 0,
  });
  const queues = canPrint ? devices.data?.filter(d => d.enabled && d.driver === 'windows-queue') ?? [] : [];
  const send = useMutation({
    retry: false,
    mutationFn: (rule: ParcelRule) => {
      const key = newOperationId();
      setOperation(key);
      return api.submitParcel(id, rule, waybill, key, place ? Number(place) : undefined);
    },
  });
  const status = useQuery({
    queryKey: ['parcel-status', user?.id, operation],
    queryFn: () => api.parcelPrintStatus(operation),
    enabled: open && !!operation && !send.isPending,
    retry: false, gcTime: 0,
    refetchInterval: query => query.state.data?.some(job =>
      ['queued', 'claimed'].includes(job.state) || job.error === 'parcel_unconfirmed'
    ) && query.state.dataUpdateCount < 125 ? 5000 : false,
  });
  const results = status.data?.length ? status.data : send.data;
  // A plain refusal queued nothing: its own sentence is enough, without the warning to check the printer.
  const refused = send.error instanceof ApiError && send.error.status < 500;
  const destination = queues.find(d => d.installation_id === pending?.destination);
  const list = prefs.data?.profiles ?? [];
  const profile = edit ?? list[0] ?? blank;
  const save = useMutation({mutationFn: api.saveParcelProfiles, retry: false,
    onSuccess: data => { client.setQueryData(queryKey, data); change(null); setSelected(null); }});
  const download = useMutation({
    retry: false,
    mutationFn: async (rule: ParcelRule) => {
      const pdf = await api.parcelSheet(id, rule, waybill, place ? Number(place) : undefined);
      const a = document.createElement('a');
      a.href = URL.createObjectURL(pdf);
      a.download = `dispatch-${id}-${rule.kind}-${rule.sheet}.pdf`;
      a.click();
      window.setTimeout(() => URL.revokeObjectURL(a.href), 30000);
    },
  });
  function update(index: number, patch?: Partial<ParcelRule>) {
    const rules = [...profile.rules];
    if (patch) rules[index] = { ...rules[index], ...patch };
    else rules.splice(index, 1);
    change({ ...profile, rules });
  }
  function choose(p: ParcelProfile) {
    setSelected(p.name);
    change(p);
    download.reset();
    save.reset();
  }
  const originalName = selected ?? list[0]?.name;
  const rest = list.filter(p => p.name !== originalName);
  const duplicate = rest.some(p => p.name.toLowerCase() === profile.name.trim().toLowerCase());
  const configured = prefs.data?.configured;
  const error = prefs.error ?? save.error ?? download.error;
  return <details className="my-3 space-y-3 text-sm" onToggle={e => setOpen(e.currentTarget.open)}>
    <summary className="cursor-pointer font-semibold">{t('pp.title')}</summary>
    {prefs.data && <>
      <div className="flex flex-wrap gap-2">
        {list.map((p, i) => <Button type="button" size="sm" variant="secondary" key={p.name}
          aria-pressed={originalName === p.name} disabled={save.isPending} onClick={() => choose(p)}>
          {i === 0 ? '★ ' : ''}{p.name}
        </Button>)}
        <Button type="button" size="sm" variant="secondary" disabled={save.isPending} onClick={() => choose(blank)}>{t('pp.new')}</Button>
      </div>
      <div className="grid gap-2 sm:grid-cols-2">
        <label className="grid gap-1">{t('pp.name')}
          <input className={field} maxLength={60} value={profile.name} disabled={save.isPending}
            onChange={e => change({ ...profile, name: e.target.value })} />
        </label>
        <label className="grid gap-1">{t('pp.place')}
          <input className={field} inputMode="numeric" value={place}
            onChange={e => { if (/^([1-9]\d{0,2}|1000)?$/.test(e.target.value)) setPlace(e.target.value); }} />
        </label>
      </div>
      {duplicate && <p role="alert">{t('pp.duplicate')}</p>}
      {!profile.rules.some(r => configured || r.kind === 'drukarmy') && <p>{t('pp.none')}</p>}
      {profile.rules.map((rule, i) => (!configured && rule.kind === 'nova_poshta') ? null :
        <fieldset key={i} disabled={save.isPending} className="flex flex-wrap items-center gap-3 rounded-lg bg-bambu-dark/50 p-3">
          <strong>{rule.kind === 'drukarmy' ? t('pp.da') : t('pp.np')}</strong>
          <label className="flex items-center gap-2">{t('pp.copies')}
            <Select value={rule.copies} onChange={e => update(i, { copies: Number(e.target.value) })}>
              {Array.from({ length: 10 }, (_, j) => <option key={j} value={j+1}>{j+1}</option>)}
            </Select>
          </label>
          <label className="flex items-center gap-2">{t('pp.sheet')}
            <Select value={rule.sheet} onChange={e => update(i, { sheet: e.target.value as ParcelRule['sheet'], destination: 'PDF' })}>
              <option value="101">{t('pp.thermal')}</option>
              <option value="A4">{t('pp.a4')}</option>
              <option value="A3">{t('pp.a3')}</option>
            </Select>
          </label>
          {rule.kind === 'drukarmy' && <label><input type="checkbox" checked={rule.per_place}
            onChange={e => update(i, { per_place: e.target.checked })} /> {t('pp.each')}</label>}
          {rule.sheet !== '101' && <>
            <label><input type="checkbox" checked={rule.landscape}
              onChange={e => update(i, { landscape: e.target.checked })} /> {t('pp.wide')}</label>
            <label><input type="checkbox" checked={rule.grid}
              onChange={e => update(i, { grid: e.target.checked })} /> {t('pp.grid')}</label>
          </>}
          {canPrint && (queues.length > 0 || rule.destination !== 'PDF') && (
            <label className="grid gap-1">{t('desktop.queue')}
              <Select value={rule.destination} onChange={e => update(i, { destination: e.target.value })}>
                <option value="PDF">{t('desktop.file')}</option>
                {rule.destination !== 'PDF' && !queues.some(d => d.installation_id === rule.destination && d.cassette_barcode === rule.sheet) &&
                  <option disabled value={rule.destination}>{t('desktop.missing')}</option>}
                {queues.filter(d => d.cassette_barcode === rule.sheet).map(d =>
                  <option key={d.id} value={d.installation_id}>{d.name || d.model} · {d.installation_id.slice(-6)}</option>)}
              </Select>
            </label>
          )}
          {queues.some(d => d.installation_id === rule.destination && d.cassette_barcode === rule.sheet) &&
            <Button type="button" size="sm" disabled={!!operation || send.isPending}
              onClick={() => setPending(rule)}>{t('desktop.send')}</Button>}
          <Button type="button" size="sm" disabled={download.isPending} onClick={() => download.mutate(rule)}>{t('pp.pdf')}</Button>
          <Button type="button" size="sm" variant="secondary" onClick={() => update(i)}>{t('pp.remove')}</Button>
        </fieldset>)}
      <div className="flex flex-wrap gap-2">
        {(['drukarmy','nova_poshta'] as const).map(kind => (!configured && kind === 'nova_poshta') ? null :
          <Button key={kind} type="button" size="sm" variant="secondary"
            disabled={save.isPending || profile.rules.length >= 10} onClick={() => change({ ...profile, rules: [...profile.rules,
              { kind, copies: 1, sheet: '101', per_place: true, landscape: false, grid: true, destination: 'PDF' }] })}>
            ＋ {t(kind === 'drukarmy' ? 'pp.da' : 'pp.np')}
          </Button>)}
        <Button type="button" size="sm" disabled={!profile.name.trim() || duplicate || save.isPending || rest.length >= 20}
          onClick={() => save.mutate([profile, ...rest])}>{t('pp.save')}</Button>
        {rest.length < list.length && <Button type="button" size="sm" variant="secondary" disabled={save.isPending}
          onClick={() => save.mutate(rest)}>{t('pp.delete')}</Button>}
      </div>
    </>}
    {pending && <ConfirmModal
      title={t('desktop.send')}
      message={t('desktop.confirm', {
        printer: destination?.name || destination?.model, suffix: pending.destination.slice(-6),
        sheet: t(pending.sheet === '101' ? 'pp.thermal' : pending.sheet === 'A4' ? 'pp.a4' : 'pp.a3'),
        kind: t(pending.kind === 'drukarmy' ? 'pp.da' : 'pp.np'),
        place: place || t('desktop.all'), copies: pending.copies,
      })}
      confirmText={t('desktop.send')} variant="default"
      confirmDisabled={!destination || send.isPending || !!operation}
      onCancel={() => setPending(null)}
      onConfirm={() => { setPending(null); send.mutate(pending); }}
    />}
    {operation && <div role="status" className="space-y-2">
      {results?.map(job => <p key={job.id}>#{job.id} · {job.error === 'parcel_unconfirmed'
        ? t('desktop.unconfirmed') : t(`desktop.${job.state}`, { defaultValue: job.state })}</p>)}
      {send.error instanceof ApiError && !results?.length && <p>{send.error.message}</p>}
      {!refused && (status.isError || (!send.isPending && !status.isPending && !results?.length)) && <p>{t('desktop.unknown')}</p>}
      <Button size="sm" type="button" variant="secondary" disabled={send.isPending || status.isFetching}
        onClick={() => status.refetch()}>{t('desktop.refresh')}</Button>
      <Button size="sm" type="button" variant="secondary" disabled={send.isPending}
        onClick={() => { setOperation(''); send.reset(); }}>{t('desktop.clear')}</Button>
    </div>}
    {error && <p role="alert">{error instanceof ApiError ? error.message : t('pp.error')}</p>}
  </details>;
}
