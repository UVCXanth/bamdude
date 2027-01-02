import { afterEach, expect, it, vi } from 'vitest';
import { fireEvent, screen, waitFor } from '@testing-library/react';
import { render } from '../../utils';
import { api, type ParcelTracking } from '../../../api/client';
import { Tracking } from '../../../components/stock/Tracking';

vi.mock('../../../hooks/useUiPreferences', () => ({
  useUiPreferences: () => ({ data: { date_format: 'iso', time_format: '24h' } }),
}));

afterEach(() => vi.restoreAllMocks());

it('keeps the quote, carrier price and payment separate and distinguishes zero from unknown', async () => {
  const booking = { issue_id: 7, operation: 'test', waybill: '20450000000001', places: 3, needs_check: false };
  const snapshot = { code: '9', status: 'Видано', checked_at: '2026-06-15T11:45:00Z', carrier_kopecks: 15055 };
  const data: ParcelTracking = { tracking: snapshot, sender_kopecks: null, payer: 'Sender', estimated_uah: '120' };
  const refresh = vi.spyOn(api, 'parcelTracking').mockResolvedValueOnce(data)
    .mockResolvedValue({ ...data, tracking: { ...snapshot, code: '888', status: 'Carrier detail' } });
  const save = vi.spyOn(api, 'parcelExpense').mockResolvedValueOnce({ ...data, sender_kopecks: 0 }).mockResolvedValue(data);
  render(<Tracking booking={booking} />);
  expect(await screen.findByText(/Received · 2026-06-15/)).toBeInTheDocument();
  expect(screen.getByText(/₴150.55/)).toBeInTheDocument();
  expect(screen.getByText(/₴120/)).toBeInTheDocument();
  const input = screen.getByRole('textbox');
  expect(input).toHaveValue('');
  fireEvent.change(input, { target: { value: '0' } });
  fireEvent.click(screen.getByRole('button', { name: /Save/ }));
  await waitFor(() => expect(input).toHaveValue('0.00'));
  expect(save).toHaveBeenCalledWith(7, 'test', '0');
  fireEvent.change(input, { target: { value: '' } });
  fireEvent.click(screen.getByRole('button', { name: /Save/ }));
  await waitFor(() => expect(save).toHaveBeenLastCalledWith(7, 'test', null));
  const button = screen.getByRole('button', { name: /Refresh Nova Poshta/ });
  await waitFor(() => expect(button).toBeEnabled());
  fireEvent.click(button);
  expect(await screen.findByText(/Carrier detail/)).toBeInTheDocument();
  expect(refresh).toHaveBeenLastCalledWith(7, true);
});
