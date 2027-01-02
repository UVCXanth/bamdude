import { afterEach, describe, expect, it, vi } from 'vitest';
import { fireEvent, screen, waitFor } from '@testing-library/react';
import { render } from '../../utils';
import { ApiError, api, type ParcelRule } from '../../../api/client';
import { ParcelProfiles } from '../../../components/stock/ParcelProfiles';

vi.mock('../../../contexts/AuthContext', async (original) => ({
  ...await original<typeof import('../../../contexts/AuthContext')>(),
  useAuth: () => ({ user: { id: 7 }, hasPermission: () => true }),
}));

const waybill = '20450000000001';
const carrier: ParcelRule = {
  kind: 'nova_poshta', copies: 1, per_place: true, sheet: '101', grid: true, landscape: false, destination: 'PDF',
};
const profiles = [{ name: 'Desk', rules: [carrier] }];

function open(configured: boolean) {
  vi.spyOn(api, 'getLabelDevices').mockResolvedValue([{
    id: 1, model: 'Thermal', enabled: true, driver: 'windows-queue', installation_id: 'win:slot:abcdef', cassette_barcode: '101',
  } as Awaited<ReturnType<typeof api.getLabelDevices>>[number]]);
  vi.spyOn(api, 'parcelProfiles').mockResolvedValue({ profiles, configured });
  render(<ParcelProfiles id={42} waybill={waybill} />);
  fireEvent.click(screen.getByText('Print profiles'));
}

afterEach(() => vi.restoreAllMocks());

describe('Parcel profiles', () => {
  it('omits the carrier without a key and preserves its saved rules when adding PrintArmy', async () => {
    const save = vi.spyOn(api, 'saveParcelProfiles').mockResolvedValue({ profiles, configured: false });
    open(false);
    const add = await screen.findByRole('button', { name: /PrintArmy/ });
    expect(screen.queryByText(/Nova Poshta/)).not.toBeInTheDocument();
    fireEvent.click(add);
    fireEvent.click(screen.getByRole('button', { name: 'Save as default' }));
    await waitFor(() => expect(save).toHaveBeenCalledOnce());
    expect(save.mock.calls[0][0][0].rules.map(r => r.kind)).toEqual(['nova_poshta', 'drukarmy']);
  });

  it('exports only the selected place and displays the reason a label does not fit', async () => {
    const request = vi.spyOn(api, 'parcelSheet').mockRejectedValue(new ApiError('Choose a larger sheet.', 422));
    open(true);
    fireEvent.change(await screen.findByLabelText(/Place ·/), { target: { value: '2' } });
    fireEvent.change(screen.getByLabelText('Paper'), { target: { value: 'A4' } });
    fireEvent.change(screen.getByLabelText('Copies'), { target: { value: '3' } });
    fireEvent.click(screen.getByRole('button', { name: 'Download PDF' }));
    expect(await screen.findByRole('alert')).toHaveTextContent('Choose a larger sheet.');
    expect(request).toHaveBeenCalledExactlyOnceWith(42, { ...carrier, sheet: 'A4', copies: 3 }, waybill, 2);
  });

  it('confirms the exact slot and refreshes a late success without submitting twice', async () => {
    const rows = [{ id: 7, state: 'failed', error: 'parcel_unconfirmed' }];
    const submit = vi.spyOn(api, 'submitParcel').mockResolvedValue(rows);
    const status = vi.spyOn(api, 'parcelPrintStatus').mockResolvedValue(rows);
    open(true);
    fireEvent.change(await screen.findByLabelText('Desktop queue'), { target: { value: 'win:slot:abcdef' } });
    const openDialog = () => fireEvent.click(screen.getByRole('button', { name: 'Print via Bridge' }));
    openDialog();
    expect(await screen.findByText(/Thermal · abcdef.*copies 1/)).toBeInTheDocument();
    fireEvent.click(screen.getByRole('button', { name: 'Cancel' }));
    expect(submit).not.toHaveBeenCalled();
    openDialog();
    fireEvent.click(screen.getAllByRole('button', { name: 'Print via Bridge' }).at(-1)!);
    expect(await screen.findByText(/Bridge has not confirmed/)).toBeInTheDocument();
    status.mockResolvedValue([{ id: 7, state: 'submitted', error: null }]);
    await waitFor(() => expect(screen.getByRole('button', { name: 'Refresh status' })).toBeEnabled());
    fireEvent.click(screen.getByRole('button', { name: 'Refresh status' }));
    expect(await screen.findByText(/Submitted to driver/)).toBeInTheDocument();
    expect(submit).toHaveBeenCalledOnce();
  });

  it.each([
    ['a refusal is told in its own words', new ApiError('The desktop printer is unavailable.', 409), false],
    ['a lost answer asks to check the printer', new TypeError('Failed to fetch'), true],
  ])('%s', async (_, failure, warns) => {
    vi.spyOn(api, 'submitParcel').mockRejectedValue(failure);
    const status = vi.spyOn(api, 'parcelPrintStatus').mockResolvedValue([]);
    open(true);
    fireEvent.change(await screen.findByLabelText('Desktop queue'), { target: { value: 'win:slot:abcdef' } });
    fireEvent.click(screen.getByRole('button', { name: 'Print via Bridge' }));
    fireEvent.click(screen.getAllByRole('button', { name: 'Print via Bridge' }).at(-1)!);
    await waitFor(() => expect(status).toHaveBeenCalled());
    if (warns) expect(await screen.findByText(/Check the printer and jobs/)).toBeInTheDocument();
    else {
      expect(await screen.findByText('The desktop printer is unavailable.')).toBeInTheDocument();
      await waitFor(() => expect(screen.getByRole('button', { name: 'Refresh status' })).toBeEnabled());
      expect(screen.queryByText(/Check the printer and jobs/)).not.toBeInTheDocument();
    }
  });
});
