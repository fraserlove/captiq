# Captiq

Captiq analyses account activity on share investment platforms to calculate UK Capital Gains Tax in accordance with HMRC share identification rules and provides information for the Capital Gains SA108 form in a Self Assessment tax return. Additionally, it provides options to view the allocation weight and unrealised gain/loss for open positions, share acquisitions and disposals, dividends paid out, interest on cash earned, and cash deposits or withdrawals. Captiq is based on [Investir](https://github.com/tacgomes/investir) by [Tiago Gomes](https://github.com/tacgomes).

## Installation and Usage

Before installing Captiq, consider using a virtual environment for the installation to avoid conflicts with other Python packages.

```sh
python -m venv .venv
source .venv/bin/activate
```

Clone the repository and install the `captiq` package:

```sh
git clone https://github.com/fraserlove/captiq.git
cd captiq
pip install .
```

Verify that `captiq` was installed successfully via `captiq --version`.

Shell completion is available for your shell and can be viewed with `captiq --show-completion` or installed with `captiq --install-completion`.

### Usage

Captiq processes data from CSV files exported from your investment platform. Currently, only _Trading 212_ is supported. You can provide individual CSV files or directories containing multiple CSV files. Captiq commands take the following form:

```sh
captiq [OPTIONS]... COMMAND [ARGS]... [FILES]...
```

- `OPTIONS` specify global options available for all commands, such as `--strict` to abort if data integrity issues are found, or `--verbose` to enable additional logging. Other options include `--csv` and `--json` to export the reports to CSV or JSON files.
- `COMMAND` specifies the command to execute, such as `orders` to view share acquisitions and disposals.
- `ARGS` are command-specific options, such as `--acquisitions` to show only acquisitions.
- `FILES` are the CSV files or directories containing CSV files to process.

Use `captiq --help` or `captiq -h` to view available options and commands, or alternatively, `captiq COMMAND --help` or `captiq COMMAND -h` for command-specific information.

The `capital-gains` command generates a capital gains report. Below the report, it shows the values to enter in the listed shares and securities boxes (23 to 27) of the SA108 form. Other commands are available to view share `holdings`, market `orders` (acquisitions and disposals), `dividends` paid out, `transfers` (cash deposits or withdrawals), and `interest` earned.

Tax years are given by the year in which they end. If no `--tax-year` argument is provided, the current tax year is used.

## Example

Suppose you have a CSV file `T212.csv` containing your Trading 212 account activity. A capital gains report can be generated as follows:

![Example capital gains report](assets/example.png)

## Additional Information

Share sub-divisions and consolidations are supported and detected automatically via the [Yahoo Finance API](https://pypi.org/project/yfinance/).

Spin-off events (demergers) are supported and detected automatically for the demergers listed in [`captiq/data/demergers.yaml`](captiq/data/demergers.yaml). When you held the original (parent) shares on the ex-date, the demerged (child) shares are added to your holdings, and the base cost of the original shares is apportioned between the two holdings using the market values of both securities on the first day of dealing after the demerger, as described in [HMRC's Capital Gains Manual](https://www.gov.uk/hmrc-internal-manuals/capital-gains-manual/cg52700). Closing prices are fetched from Yahoo Finance and cached. Demergers that are not in the built-in list can be added to a user demergers file (see `--demergers` in `captiq --help`) using the same format. Set `cost_apportionment` to use a specific fraction of the base cost for the demerged shares instead, for example one published by the company.

No special handling of accumulation shares in investment funds (where dividends or interest are automatically reinvested) is currently supported. This may result in different tax implications than what is reported.

Multi-currency accounts in Trading 212 are partially supported. It is possible to view orders, dividends, interest and transfers whose total is not in pound sterling, but it is not possible to calculate capital gains tax at the moment.

## Disclaimer

The information provided by Captiq might be inaccurate or simply not correct for your specific circumstances. Use the software at your own risk and always seek advice from a professional accountant before submitting your Self-Assessment tax return.

## License

Captiq is licensed under the MIT License. See the [LICENSE](LICENSE) file for more details.