SOL-hold rows written before the commit that allow-lists the wallet id SOL have no wallet key. Each slot's one wallet-less equity row is the SOL hold. Those rows stay as they were written. Later runs only append.

Known public token mint and pool id fields in rewritten state must survive a later reload. Wallet ids stay redacted. Recovery restores those values only in the fields where they belong and does not add them to the global scrub allow-list. If an R3 roster mint was already saved as `[redacted]`, the next run restores it from the public recovery map or from a sibling roster row with the same symbol, listing date, source, and Binance symbol. R3 resumes only when it turned off after ranking a redacted mint. Append-only history is not rewritten.

A `getTokenSupply` HTTP 429 or other temporary RPC failure is logged as skip `429`, not as missing supply.
