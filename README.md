# Avalanche L1s: launched vs used

Of all the Avalanche L1s that exist, how many are used, by how many addresses, and what do they pay back to the network?

Live page: https://ali3n110.github.io/avalanche-l1-dashboard/

A static page and a Python pipeline (standard library only). A GitHub Action refreshes the data once a day. No API key is needed and none is stored.

## Definitions

| Term | Meaning here |
|---|---|
| Subnet record | Any subnet created on the P-Chain |
| L1 | A subnet with a completed `ConvertSubnetToL1Tx` (ACP-77) |
| Active validator | A registered L1 validator with a prepaid balance above zero |
| L1 with transactions | At least one transaction in the last 30 complete UTC days in a public source |
| Daily senders | Distinct addresses that sent a transaction on one chain in one UTC day |
| Active | 100 or more daily senders on average over 30 days, confirmed from blocks. A day that was not read counts as zero here |
| Not confirmed | The average reaches 100, or is unknown, but too few blocks were read to confirm it |
| Low activity | Transactions, but fewer than 100 daily senders |
| Inactive | Every day was read and none had a transaction |
| No public data | No public RPC, explorer or index could be read |

Rules that follow from these:

- The three data states (transactions seen, confirmed zero, no public data) are never merged. Missing data is never zero.
- A chain without public data may be private or permissioned and in use. It is never called inactive. Counts of used L1s are therefore minimums.
- The C-Chain is a benchmark. It is not in any L1 count or total.
- GUNZ runs as a legacy subnet: the P-Chain has no conversion for it. It is in the table and left out of L1 counts and totals.
- Senders are addresses, not people. Sums over chains are labelled "not unique", because one address can use several chains.
- A short validator runway does not mean a chain will close. Balances can be topped up.
- Findings on the page are written by `scripts/l1dash/model.py` from the data. They state changes, never causes.

## Sources

| Data | First source | Second source |
|---|---|---|
| Subnets, conversions, L1 validators, balances | Avalanche Data API | P-Chain node, every L1 with an active validator |
| Fee price | P-Chain `getValidatorFeeState` | none needed, chain state |
| Transactions, chains indexed by Builder Hub | Builder Hub | Blocks read from the public RPC, Routescan |
| Transactions, other chains | Blocks read from the public RPC | Routescan or Blockscout where they cover the chain |
| Daily senders | Blocks read from the public RPC | Builder Hub where it covers the chain |
| Daily senders, Dexalot, GUNZ, and any chain with fewer than 25 of the last 30 days read from blocks | Builder Hub | none |
| C-Chain transactions and fees | Builder Hub | Routescan |
| L1 validator fee history | Builder Hub | none, about a month late |
| ICM on the C-Chain | Builder Hub | Teleporter contract logs |
| AVAX price | Coinbase daily close | Kraken |
| Categories | Builder Hub repository, `l1-chains.json` | none, otherwise "Uncategorized" |

`config/chains.json` lists the public endpoint of each chain. It holds no figures.

### Counting from blocks

For each UTC day the pipeline finds the first and last block by timestamp, reads every block in between with its transactions, counts transactions and distinct `from` addresses, and checks that each block's `parentHash` matches the block before it. A day is stored only when no block is missing. Results are cached in `data/cache/rpc`. Chains on the same host are read one after another under a rate cap, and a node's request to pause is respected.

## Validation

`data/validation.json` lists every check of the last published run, `data/health.json` its status.

A run fails, and the last good data stays live, when:

- a source changes its shape, or the page would be more than 2 days behind
- Builder Hub or the set of public chains shrinks by 10% or more, or the number of L1s goes down
- a second source differs by more than the limit (0.5% to 1% for transactions of large chains, 1% for validators, balances and C-Chain fees, 3% for price)
- daily values do not add up to a chain's all-time counter, table rows do not add up to the totals, or funnel steps and cohorts do not add up
- a series has a missing day or a negative value
- a total moves 10x in a day within the last 30 days, or a large chain or GUNZ does and no second reading confirms it

For GUNZ the second reading is Routescan, or the transaction counts of the chain's own blocks when Routescan has no matching value. A day with no block is confirmed this way as a real zero.

The page then says that it shows older data. New data is also held back when any block of the page cannot draw it (`scripts/check_render.py`).

## Limits

- L1s with active validators but no public data: their activity is unknown.
- Henesys: no public source publishes its daily transaction senders. The Avalanche metrics API has an "activeSenders" series, but it uses a broader definition: about 13,000 for 2026-11-18, while 500 blocks from that day held 77 transaction senders against 88 in 500 blocks of 2026-12-20, a day that was read in full and had 1,602. That series is not used. Its blocks are read day by day, so its average uses the days read so far, which the table states. It is left out of the summed sender total until 60 days are complete.
- Apertum and OmniCoin blocks are read from 2026-10-21. Totals over all L1s start there. The longer line on the chart holds only L1s whose every day since 2024-12-16 was read.
- Some small chains have a single source: blocks from one public node. The page names them.
- Builder Hub's sender count can be broader than transaction senders. For Beam the 30-day average to 2026-12-21 is 118 against 59 from blocks, for Dinari 281 against 131 on 2026-12-21. An average never mixes the two counts, and the table marks the chains that use the Builder Hub count.
- Validator count and balance per L1 have no public history. The archive in `data/archive` starts on 2026-12-22 and is never backfilled.
- There is no public record of when each L1 lost its last validator, so the page shows cohorts by today's state and no 30, 90 or 180 day survival rate.
- ICM covers messages to and from the C-Chain only. When Builder Hub returns no value for a day, the day is counted from the Teleporter contract logs, and the checks table says so.
- Many conversions are tests. The P-Chain does not mark them.

## Run it

```
python scripts/build_data.py          # refresh data/, exit 0 published, 1 error, 2 validation failed
python -m unittest discover -s tests  # unit tests and page contract
python scripts/check_render.py        # every block draws in headless Chrome or Edge
python scripts/verify_headlines.py    # compare the live page with fresh direct queries
python -m http.server                 # view the page locally
```

`scripts/backfill.py [chain_id ...]` fills older block counts.

## Files

- `data/summary.json`, `chains.json`, `activity.json`, `fees.json`, `icm.json`, `validators.json`: what the page reads
- `data/archive/`: one network row and one row per L1 for each day since 2026-12-22, and daily P-Chain L1 operations
- `scripts/l1dash/`: `sources/` (fetching), `model.py` (definitions and calculations), `validate.py`, `build.py`

## License

MIT. Charts use [uPlot](https://github.com/leeoniya/uPlot) (MIT). Not affiliated with Ava Labs or the Avalanche Foundation. Not financial advice.
