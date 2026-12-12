from collections.abc import Sequence
from datetime import date, timedelta
from decimal import Decimal
from pathlib import Path
from typing import Protocol

import yfinance as yf
import yaml
from moneyed import Money

from captiq.exceptions import CaptiqError
from captiq.providers.exceptions import DataProviderError
from captiq.providers.demergers import load_demergers
from captiq.providers.types import Demerger, SecurityInfo, Split
from captiq.trhistory import Transactions
from captiq.types import ISIN
from captiq.logging import logger

class SecurityProvider(Protocol):
    def fetch_info(self, isin: ISIN) -> SecurityInfo:
        pass

    def fetch_price(self, isin: ISIN) -> Money:
        pass

    def fetch_close_price(self, isin: ISIN, on_or_after: date) -> tuple[date, Money]:
        pass

class YahooSecurityProvider(SecurityProvider):
    def fetch_info(self, isin: ISIN) -> SecurityInfo:
        try:
            yf_data = yf.Ticker(isin)
            name = yf_data.info['shortName']
        except Exception as ex:
            logger.debug(f'Exception from yfinance: {repr(ex)}')
            raise DataProviderError(f'Failed to fetch information for {isin}')

        splits = [Split(pd_date.to_pydatetime(), Decimal(ratio)) for pd_date, ratio in yf_data.splits.items()]
        return SecurityInfo(name, splits)

    def fetch_price(self, isin: ISIN) -> Money:
        try:
            yf_data = yf.Ticker(isin)
            price = Decimal(yf_data.info['currentPrice'])
            currency = yf_data.info['currency']
        except Exception as e:
            logger.debug(f'Exception from yfinance: {repr(e)}')
            raise DataProviderError(f'Failed to fetch last price for {isin}')

        return to_money(price, currency)

    def fetch_close_price(self, isin: ISIN, on_or_after: date) -> tuple[date, Money]:
        """Return the date and unadjusted closing price of the first trading day on or after the given date."""
        try:
            yf_data = yf.Ticker(isin)
            history = yf_data.history(start=on_or_after, end=on_or_after + timedelta(days=10), auto_adjust=False, actions=False)
            trading_date = history.index[0].date()
            price = Decimal(str(history['Close'].iloc[0]))
            currency = yf_data.history_metadata.get('currency') or yf_data.info['currency']

            # Yahoo adjusts historical prices for any splits that happened afterwards, so undo those adjustments
            for pd_date, ratio in yf_data.splits.items():
                if pd_date.date() > trading_date:
                    price *= Decimal(str(ratio))
        except Exception as ex:
            logger.debug(f'Exception from yfinance: {repr(ex)}')
            raise DataProviderError(f'Failed to fetch closing price for {isin} on or after {on_or_after}')

        return trading_date, to_money(price, currency)

def to_money(price: Decimal, currency: str) -> Money:
    if currency == 'GBp':
        currency = 'GBP'
        price *= Decimal('0.01')
    return Money(price, currency)

def is_spin_off_adjustment(split: Split, demerger: Demerger) -> bool:
    """
    Yahoo Finance records demergers as share splits on the parent security, with a ratio used to adjust historical
    prices for the value distributed (e.g. 1.046 for IBM on the Kyndryl spin-off). These do not change the number of
    shares held and must be ignored.
    """
    return abs((split.date.date() - demerger.date).days) <= 3

class SecurityData:
    def __init__(
        self,
        tr_hist: Transactions,
        cache_file: Path,
        security_provider: SecurityProvider | None = None,
        demergers: Sequence[Demerger] | None = None,
        demergers_file: Path | None = None,
    ) -> None:
        self._security_provider = security_provider or YahooSecurityProvider()
        self._tr_hist = tr_hist
        self._cache_file = cache_file
        self._security_info: dict[ISIN, SecurityInfo] = {}
        self._security_price: dict[ISIN, Money] = {}
        self._cost_apportionments: dict[str, Decimal] = {}
        self._demergers = self._relevant_demergers(load_demergers(demergers_file) if demergers is None else demergers)

        self._initialise()

    def get_security_info(self, isin: ISIN) -> SecurityInfo:
        return self._security_info[isin]

    def get_security_name(self, isin: ISIN) -> str | None:
        if name := self._tr_hist.get_security_name(isin):
            return name
        if (info := self._security_info.get(isin)) and info.name:
            return info.name
        return next((d.child_name for d in self._demergers if d.child == isin and d.child_name), None)

    @property
    def demergers(self) -> Sequence[Demerger]:
        """Demergers that may affect the securities in the transaction history, sorted by date."""
        return self._demergers

    def get_splits(self, isin: ISIN) -> Sequence[Split]:
        """Return the share splits for a security, excluding price adjustments recorded as splits for demergers."""
        splits = self._security_info[isin].splits if isin in self._security_info else []
        demergers = [d for d in self._demergers if d.parent == isin]
        result = []
        for split in splits:
            if demerger := next((d for d in demergers if is_spin_off_adjustment(split, d)), None):
                logger.debug(f'Ignoring split with ratio {split.ratio} on {split.date.date()} for {isin} as it relates '
                             f'to the demerger of {demerger.child_name or demerger.child}')
                continue
            result.append(split)
        return result

    def get_cost_apportionment(self, demerger: Demerger) -> Decimal:
        """
        Return the fraction of the parent's base cost allocated to the child shares. Unless given explicitly, this
        is calculated from the market values of both holdings on the first day of dealing after the demerger.
        See: https://www.gov.uk/hmrc-internal-manuals/capital-gains-manual/cg52700
        """
        if demerger.cost_apportionment is not None:
            return demerger.cost_apportionment

        if (fraction := self._cost_apportionments.get(demerger.key)) is not None:
            return fraction

        description = f'{demerger.parent_name or demerger.parent} ({demerger.parent}) → ' \
                      f'{demerger.child_name or demerger.child} ({demerger.child})'
        try:
            trading_date, child_price = self._security_provider.fetch_close_price(demerger.child, demerger.date)
            parent_date, parent_price = self._security_provider.fetch_close_price(demerger.parent, trading_date)
            if parent_date != trading_date:
                raise DataProviderError(f'No closing price for {demerger.parent} on {trading_date}')
            if parent_price.currency != child_price.currency:
                raise DataProviderError(f'Prices are in different currencies ({parent_price.currency.code} and {child_price.currency.code})')
        except DataProviderError as ex:
            raise CaptiqError(
                f'Unable to calculate the cost apportionment for the demerger {description}: {ex}. '
                f'Set \'cost_apportionment\' for this demerger in a demergers file (see --demergers)'
            )

        child_value = child_price.amount * demerger.ratio
        fraction = child_value / (child_value + parent_price.amount)
        logger.info(f'Demerger {description}: apportioning {fraction:.2%} of the base cost to the demerged shares '
                    f'(closing prices on {trading_date}: {parent_price.amount:.2f} and {child_price.amount:.2f} {child_price.currency.code})')

        self._cost_apportionments[demerger.key] = fraction
        self._update_cache()
        return fraction

    def get_security_price(self, isin) -> Money | None:
        if price := self._security_price.get(isin):
            return price

        if self._security_provider:
            try:
                price = self._security_provider.fetch_price(isin)
                logger.debug(f'Using {round(price.amount, 2)} {price.currency.code} share price for {isin}')
                self._security_price[isin] = price
            except DataProviderError as ex:
                logger.warning(str(ex))

        return price

    def _relevant_demergers(self, demergers: Sequence[Demerger]) -> Sequence[Demerger]:
        """Select the demergers whose parent security was held (or could have been held) on the ex-date."""
        first_order: dict[str, date] = {}
        for order in self._tr_hist.orders:
            first_order.setdefault(order.isin, order.date)

        relevant: list[Demerger] = []
        for demerger in sorted(demergers, key=lambda d: d.date):
            if (held_from := first_order.get(demerger.parent)) and held_from < demerger.date:
                relevant.append(demerger)
                # The demerged shares may themselves be the parent of a later demerger
                if demerger.child not in first_order or demerger.date < first_order[demerger.child]:
                    first_order[demerger.child] = demerger.date

        return relevant

    def _initialise(self) -> None:
        self._load_cache()

        orders = self._tr_hist.orders
        update_cache = False

        securities = list(self._tr_hist.securities)
        known = {isin for isin, _ in securities}
        for demerger in self._demergers:
            if demerger.child not in known:
                securities.append((demerger.child, demerger.child_name))
                known.add(demerger.child)

        for isin, name in securities:
            if (security_info := self._security_info.get(isin)):
                # Securities only received through a demerger have no orders, so use the latest order of any security
                last_order = next((o for o in reversed(orders) if o.isin == isin), orders[-1] if orders else None)

                if last_order is None or security_info.last_updated > last_order.timestamp:
                    logger.debug(f'Securities cache for {name} ({isin}) is up-to-date')
                    continue

            self._security_info[isin] = SecurityInfo(name, [])
            update_cache = True

            if self._security_provider:
                logger.info(f'Fetching information for {isin} - {name}')
                try:
                    self._security_info[isin] = self._security_provider.fetch_info(isin)
                except DataProviderError as ex:
                    logger.warning(str(ex))

        if update_cache:
            self._update_cache()

        # Resolve demerger cost apportionments up front so that any problem is reported before calculations start
        for demerger in self._demergers:
            self.get_cost_apportionment(demerger)

    def _load_cache(self) -> None:
        if self._cache_file.exists():
            logger.debug(f'Loading securities cache from {self._cache_file}')

            with self._cache_file.open('r') as file:
                if data := yaml.load(file, Loader=yaml.FullLoader):
                    self._security_info = {ISIN(k): v for k, v in (data.get('securities') or {}).items()}
                    self._cost_apportionments = {k: Decimal(str(v)) for k, v in (data.get('demergers') or {}).items()}

    def _update_cache(self) -> None:
        logger.debug(f'{"Updating" if self._cache_file.exists() else "Creating"} securities cache on {self._cache_file}')
        self._cache_file.parent.mkdir(parents=True, exist_ok=True)
        securities_info = dict(sorted(self._security_info.items()))
        securities_info = {str(isin): info for isin, info in securities_info.items()}
        data = {'securities': securities_info}
        if self._cost_apportionments:
            data['demergers'] = {k: str(v) for k, v in sorted(self._cost_apportionments.items())}

        with self._cache_file.open('w') as file:
            yaml.dump(data, file, sort_keys=False) 