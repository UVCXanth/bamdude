import { useState } from 'react';
import { useTranslation } from 'react-i18next';
import { useQuery, useMutation, useQueryClient } from '@tanstack/react-query';
import { api, ApiError, type ParcelProfile, type ParcelRule } from '../../api/client';
import { useAuth } from '../../contexts/AuthContext';
import { Select } from '../Select';
import { Button } from '../Button';

const field = 'rounded border border-bambu-gray/40 bg-bambu-dark p-2 text-white';
const blank: ParcelProfile = { name: '', rules: [] };

export function ParcelProfiles({ id, waybill }: { id: number; waybill: string }) {
  const { user } = useAuth();
  const [open, setOpen] = useState(false);
  const [edit, change] = useState<ParcelProfile | null>(null);
  const [selected, setSelected] = useState<string | null>(null);
  const [place, setPlace] = useState('');
  const { t } = useTranslation();
  const client = useQueryClient();
  const queryKey = ['parcel-profiles', user?.id];
  const prefs = useQuery({queryKey, queryFn: api.parcelProfiles, enabled: open && !!user, retry: false, gcTime: 0});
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
            <Select value={rule.sheet} onChange={e => update(i, { sheet: e.target.value as ParcelRule['sheet'] })}>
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
    {error && <p role="alert">{error instanceof ApiError ? error.message : t('pp.error')}</p>}
  </details>;
}
