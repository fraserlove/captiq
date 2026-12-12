from datetime import date, timedelta
from decimal import Decimal
from pathlib import Path
from typing import Protocol
import math

import yfinance as yf
import yaml
from moneyed import Money

from captiq.exceptions import CaptiqError
from captiq.providers.exceptions import DataProviderError
from captiq.providers.types import Demerger, SecurityInfo, Split
from captiq.trhistory import Transactions
from captiq.types import ISIN
from captiq.logging import logger

DEMERGERS_FILE = Path(__file__).parent.parent / 'data' / 'demergers.yaml'

class SecurityProvider(Protocol):
    def fetch_info(self, isin: ISIN) -> SecurityInfo:
        pass

    def fetch_price(self, isin: ISIN) -> Money:
        pass

    def fetch_close_price(self, isin: ISIN, day: date) -> tuple[date, Money]:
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

    def fetch_close_price(self, isin: ISIN, day: date) -> tuple[date, Money]:
        try:
            yf_data = yf.Ticker(isin)
            history = yf_data.history(start=day, end=day + timedelta(days=10), auto_adjust=False)
            trading_day = history.index[0].date()
            # Undo Yahoo's adjustment of historical prices for later splits
            splits = [Decimal(str(r)) for d, r in yf_data.splits.items() if d.date() > trading_day]
            price = Decimal(str(history['Close'].iloc[0])) * math.prod(splits)
            currency = yf_data.history_metadata['currency']
        except Exception as e:
            logger.debug(f'Exception from yfinance: {repr(e)}')
            raise DataProviderError(f'Failed to fetch closing price for {isin} on {day}')

        return trading_day, to_money(price, currency)

def to_money(price: Decimal, currency: str) -> Money:
    if currency == 'GBp':
        currency = 'GBP'
        price *= Decimal('0.01')
    return Money(price, currency)

class SecurityData:
    def __init__(self, tr_hist: Transactions, cache_file: Path, security_provider: SecurityProvider | None = None) -> None:
        self._security_provider = security_provider or YahooSecurityProvider()
        self._tr_hist = tr_hist
        self._cache_file = cache_file
        self._security_info: dict[ISIN, SecurityInfo] = {}
        self._security_price: dict[ISIN, Money] = {}
        self._cost_apportionments: dict[str, str] = {}

        # Demergers of securities held before the ex-date
        demergers = [Demerger(d['parent'], d['child'], d['date'], Decimal(str(d['ratio'])))
                     for d in yaml.safe_load(DEMERGERS_FILE.read_text())]
        self.demergers = [d for d in demergers if any(o.isin == d.parent and o.date < d.date for o in tr_hist.orders)]

        self._initialise()

    def get_security_info(self, isin: ISIN) -> SecurityInfo:
        return self._security_info[isin]

    def get_cost_apportionment(self, demerger: Demerger) -> Decimal:
        """Fraction of the parent's base cost allocated to the child, from closing prices on the first day of dealing."""
        key = f'{demerger.parent} {demerger.child}'
        if key not in self._cost_apportionments:
            try:
                day, child_price = self._security_provider.fetch_close_price(demerger.child, demerger.date)
                _, parent_price = self._security_provider.fetch_close_price(demerger.parent, day)
            except DataProviderError as ex:
                raise CaptiqError(f'Unable to apportion base cost for demerger of {demerger.child}: {ex}')
            child_value = child_price * demerger.ratio
            self._cost_apportionments[key] = str(child_value / (child_value + parent_price))
            self._update_cache()
        return Decimal(self._cost_apportionments[key])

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

    def _initialise(self) -> None:
        self._load_cache()

        orders = self._tr_hist.orders
        update_cache = False

        securities = {d.child: '' for d in self.demergers} | dict(self._tr_hist.securities)
        for isin, name in securities.items():
            if (security_info := self._security_info.get(isin)):
                last_order = next((o for o in reversed(orders) if o.isin == isin), orders[-1])

                if security_info.last_updated > last_order.timestamp:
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

        for d in self.demergers:
            # Yahoo records a demerger as a split of the parent to adjust its historical prices; ignore it
            info = self._security_info[d.parent]
            info.splits = [s for s in info.splits if abs((s.date.date() - d.date).days) > 3]
            self.get_cost_apportionment(d)

    def _load_cache(self) -> None:
        if self._cache_file.exists():
            logger.debug(f'Loading securities cache from {self._cache_file}')

            with self._cache_file.open('r') as file:
                if data := yaml.load(file, Loader=yaml.FullLoader):
                    self._security_info = {ISIN(k): v for k, v in data['securities'].items()}
                    self._cost_apportionments = data.get('demergers', {})

    def _update_cache(self) -> None:
        logger.debug(f'{"Updating" if self._cache_file.exists() else "Creating"} securities cache on {self._cache_file}')
        self._cache_file.parent.mkdir(parents=True, exist_ok=True)
        securities_info = dict(sorted(self._security_info.items()))
        securities_info = {str(isin): info for isin, info in securities_info.items()}
        data = {'securities': securities_info, 'demergers': self._cost_apportionments}

        with self._cache_file.open('w') as file:
            yaml.dump(data, file, sort_keys=False) 