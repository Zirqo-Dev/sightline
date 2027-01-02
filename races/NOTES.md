SOL-hold rows written before the commit that allow-lists the wallet id SOL have no wallet key. Each slot's one wallet-less equity row is the SOL hold. Those rows stay as they were written. Later runs only append.

Public token mints in rewritten snapshots must stay on the allow list after state is reloaded. Wallet ids stay redacted. If an R3 roster mint was already saved as `[redacted]`, the next run restores it from the public recovery map or from a sibling roster row with the same symbol, listing date, source, and Binance symbol. Append-only history is not rewritten.

R5 freezes once per ISO week on the first run that can fetch the universe. A missed Monday 00:12 run no longer leaves `freeze_slot` empty for the rest of the race. The freeze uses that run's slot and token lists. A later run in the same week does not freeze again.

A `getTokenSupply` HTTP 429 or other temporary RPC failure is logged as skip `429`, not as missing supply.
