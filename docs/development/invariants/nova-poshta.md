# Invariants: Nova Poshta

Full text of the rules that [`CLAUDE.md`](../../../CLAUDE.md) keeps in short form, with the reasons and the history behind them. `Vault:` pointers name notes in the maintainer's private knowledge base; everything a contributor needs is here.

## Each shipper owns their key and dispatch locations

Keep the key encrypted and write-only. The connection check exposes the status and sender count. End database transactions before carrier calls. Verify saved senders, contacts and addresses across pages and recheck the saved configuration under lock before replacing the key. A missing entry or incomplete verification keeps the previous key. Never expose carrier responses or credentials in errors.

A location supplies a default amount in whole UAH for the entire waybill. An existing stored amount is read once regardless of product or package count. Guard: `test_nova_poshta.py`. Vault: `inv-np-key-belongs-to-the-shipper`.

## One declared value covers the whole waybill

Send one Cost with all places. Product count and package count never multiply the declared amount. Check the locations before quoting and decline a different AssessedCost. The delivery price is separate. A rate-limited directory read or price request gets one delayed retry. A document save must never be replayed automatically. A parcel locker is left unverified and gets no price: no documented rule was found for several places in one. Guard: `test_np_quote.py`. Vault: `inv-np-one-declared-value`.

## A waybill is asked for once, and only a refusal is asked again

Commit one reservation before save. A refused save can be retried explicitly after rechecking the carrier list, shipment and price. A matching operation blocks retry or release even with operator confirmation. Other parcels for the same recipient do not block retry after a refusal.

Keep an ambiguous save reserved for at least two minutes. If the original key is unavailable, the seven-day window elapsed, the carrier cannot verify the list or another parcel shares the phone, show the reason and require explicit confirmation after checking the carrier account. The list is read after the confirmation as well, with whatever key the person has now: a new key of the same account still finds our operation. Recheck the reservation under lock and log the override reason. Release never creates a shipment. A corrected dispatch number retires its old link. Formatting alone preserves it.

Creation is opt-in via `BAMDUDE_NP_CREATE`. Recovery never issues stock again. Guard: `test_np_booking.py`, `test_np_booking_postgres.py`. Vault: `inv-np-waybill-asked-for-once`.

## Nova Poshta is asked before a dispatch writes, and its document is sent after the dispatch is committed

Read the price, branches and contact with no database transaction open. The carrier answers in seconds: asked inside the dispatch's transaction it kept every other writer of SQLite waiting. A page with 50 carrier records is full even if some rows are unusable, and a page may hold up to 100 whatever `Limit` asks for, so every row of an answer is kept. Match private contacts by surname, first name and phone. A new phone never edits a saved contact. A manual choice takes priority. A partial or repeated directory must not supply an automatic match.

Inside the dispatch transaction compare the account, key, sender location, phone, units and packing with the validated request. A change rolls back the stock movement. Commit the note, reservation and any photo report together before the single carrier save. Only an unknown outcome holds the photo report, including during a full refresh; `drukarmy_reports.waiting_for_waybill` alone decides it, for the sending and for the page, which says that the report waits for the note's waybill. A refusal leaves the goods issued and stops automatic reporting until a person retries the report, with or without a number, or chooses another delivery method. An unrelated parcel reported on the site does not block booking or retry.

A local administrator may release an unknown reservation only if the owner is gone or inactive. Require confirmation, use the administrator's own key, recheck ownership and record the decision. This grants no access to link or retry on another account.

Typing and pricing only read the address book. Only on explicit dispatch with `BAMDUDE_NP_CREATE` can `ask` add a private contact, after checking the price and before the first local write. The window shows the surname and the first name apart before the press. Send Ukrainian names with one kind of apostrophe and include MiddleName even if empty. Use the outer Ref from CounterpartyGeneral.save for Recipient, ContactPerson.data[0].Ref for ContactRecipient and the priced city and branch references. After a lost answer read again instead of repeating the write. An address book too long to be read to its end does not stop a new recipient: saving a person who is there already gives the same contact. Refusal, uncertainty or ambiguity stops the dispatch. A contact can outlive a failed local transaction, so look for it on each new attempt.

Guard: `test_order_fulfilment_api.py`, `test_np_directory.py`, `test_np_booking.py`, `test_drukarmy_reports.py`. Vault: `inv-np-asked-before-the-dispatch-writes`.

## Saved parcel documents belong to the dispatch note and never change

Only the signed-in operator allowed to issue goods may save or read a sticker. Save only the server-rendered PDF after rechecking the report and the locked dispatch note; on SQLite the lock is `take_write_lock`, or a number changed between the check and the insert would leave a version that no change retired. Keep one version per issue, kind, place and version number. Place zero covers the whole batch. A repeat reads the current version without contacting PrintArmy.

Compare the Nova Poshta number through `drukarmy_shipping.key` and store that key. Retire versions when the number changes, even if the first number later returns. A change of formatting keeps them current. Historical downloads remain available for the life of the dispatch note.

The PDFs contain the recipient's name, phone number and address and are part of every database backup.

Guard: `test_drukarmy_shipping_api.py`. Vault: `inv-parcel-documents-never-change`.

## Nova Poshta markings are saved only as a complete, verified set

The shipper who owns the confirmed booking requests the 100 × 100 mm PDF explicitly. Use the stored carrier reference and personal key on the server. The URL contains the key, so never log it, follow redirects or pass it to the browser or PDF child. A failed request can be tried later (503). An invalid set saves nothing (502).

Preserve the original bytes at place zero. The disposable PDFium child checks page count, size, the printed place above its total and the digits of the label code before making a 300 dpi copy for each place. Refuse an unfamiliar layout or order; a single place has no order, so only its number is checked, whatever its two cells hold. The copies are gray: in colour, fifty pages ran into the child's own processor limit. The first page carries the waybill, the rest add a four-digit suffix starting at 0001. Linux limits memory, CPU time and file size. On Windows the child waits for the parent to attach the memory-limited Job before opening the file.

Close the transaction before the request and rendering. Recheck the owner, operation, carrier reference, waybill and place count under the dispatch lock, including the SQLite write lock. Store the full set together in m349's parcel documents. A repeated request reads the current set locally. Retired pages cannot be read through the marking routes or the PrintArmy sticker routes.

Guard: `test_np_markings.py`, `test_pdf_thumbnail.py`. Vault: `inv-np-markings-complete-verified-set`.

## Parcel sheets preserve the size of each original PDF page

Profiles are ordered per shipper (m351). The first profile is the default. An empty profile prints nothing. Saving a profile or downloading a sheet never books a shipment or sends a job to a printer. A shipper can use PrintArmy stickers without a Nova Poshta key.

Use a booking's place count only when its waybill matches the dispatch note after normalisation. Otherwise count the packed boxes or fall back to one. A Nova Poshta sheet also requires the current booking owner. For PrintArmy, require a confirmed report with the same waybill. Use only current documents for this note.

The numbered carrier copies are already pictures. To avoid resampling the bars, take the requested pages from the saved original (place zero) and place each as a PDF form with translation alone. Repeat the same sticker for PrintArmy. Centre each label in its cell and never scale it. The carrier's 100 mm form comes on a page of about 101 × 101.5 mm, so a page may be up to a millimetre larger than the paper (`parcel_profiles.SLACK_MM`) and loses only its blank margin; a larger one is refused. Use the same isolated child and limits as for the markings, with a 24 MiB limit for the complete sheet. Keep all PDF parsing out of the web server.

Guard: `test_np_markings.py`, `test_drukarmy_shipping_api.py`, `test_migration_m351.py`. Vault: `inv-parcel-sheet-keeps-the-original-size`.

## The sender's expense belongs to one confirmed dispatch and only its current waybill

A tracking pass reads one active booking with its owner's key and permissions. It waits at least 30 minutes between automatic attempts in a running process, even on a failed read. Automatic checks cover the first 45 days. An operator may refresh a confirmed waybill manually. The read holds no database transaction. Under the note lock, check the operation, number and credential again before saving a matching reply. Retain the previous snapshot on failure.

The application owns the tracking task. PrintArmy's hold and sync cadence are independent. Shutdown and restore cancel the read and await session cleanup before replacing data. No carrier write needs replay.

The operator records whole-dispatch spending in kopecks. Null means unknown and zero is a known amount. Quotes and carrier prices are separate. Prometheus reads only matching confirmed bookings by note issue date, once per dispatch regardless of the number of boxes. It exposes no identifiers.

When the number changes, retire the saved documents and cancel queued jobs of that note in the same transaction. Clear their PNGs and keep the operation keys. A claimed page might already be on paper. Do not cancel it or any other note's job. Older jobs without a note id cannot be attributed from their operation UUID.

Guard: `test_np_booking.py`, `test_np_booking_postgres.py`, `test_np_markings.py`, `test_production_metrics.py`, `test_migration_m353.py`. Vault: `inv-np-expense-belongs-to-the-dispatch`.
