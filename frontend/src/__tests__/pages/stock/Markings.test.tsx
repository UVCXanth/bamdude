import { afterEach, describe, expect, it, vi } from 'vitest';
import { fireEvent, screen } from '@testing-library/react';
import { render } from '../../utils';
import { ApiError, api } from '../../../api/client';
import { Markings } from '../../../components/stock/Markings';

const booking = { issue_id: 42, operation: 'op', waybill: '20450000000001', places: 2, needs_check: false };

afterEach(() => vi.restoreAllMocks());

describe('Nova Poshta markings', () => {
  it.each([502, 503])('shows the server refusal for %i without a second request', async status => {
    vi.spyOn(api, 'npMarkings').mockResolvedValue([]);
    const message = 'Carrier message ' + status;
    const obtain = vi.spyOn(api, 'obtainMarkings').mockRejectedValue(new ApiError(message, status));
    render(<Markings booking={booking} />);
    const save = await screen.findByRole('button');
    expect(obtain).not.toHaveBeenCalled();
    fireEvent.click(save);
    expect(await screen.findByRole('alert')).toHaveTextContent(message);
    expect(obtain).toHaveBeenCalledExactlyOnceWith(42, 'op');
  });

  it('offers the original and each saved place without requesting the carrier', async () => {
    vi.spyOn(api, 'npMarkings').mockResolvedValue([0, 1, 2].map(place => ({ id: place + 1, place, version: 1 })));
    const obtain = vi.spyOn(api, 'obtainMarkings');
    render(<Markings booking={booking} />);
    expect(await screen.findAllByRole('button')).toHaveLength(3);
    expect(obtain).not.toHaveBeenCalled();
  });
});
