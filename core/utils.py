"""
core/utils.py

This file contains utility functions that are used throughout the application.
It also contains functions used to fetch data from the Internet, such as the
exchange rate of a currency.

"""

from django.db import transaction
from django.db.models import F, Sum
from core.models import Currency, ExchangeRate, TagHistory, Tag
from bs4 import BeautifulSoup
import decimal
import datetime
import requests
import urllib3

def get_current_exchange_rates():
    """
    Summary:
        Fetches the current active exchange rates from the database (one deterministic row per pair).

    Returns:
        list of dict: Active exchange rates with 'exchange_rate', 'currency1', and 'currency2'.
    """
    ers = ExchangeRate.objects.filter(active=True).order_by('currency1', 'currency2', '-date', '-id').values(
        'exchange_rate', 'currency1', 'currency2'
    )
    if not ers.exists():
        latest = ExchangeRate.objects.order_by('-date').values_list('date', flat=True).first()
        if not latest:
            return []
        ers = ExchangeRate.objects.filter(date=latest).order_by('currency1', 'currency2', '-date', '-id').values(
            'exchange_rate', 'currency1', 'currency2'
        )

    unique = {}
    for rate in ers:
        key = (rate['currency1'], rate['currency2'])
        if key not in unique:
            unique[key] = rate
    return list(unique.values())

def get_exchange_rates_as_of(as_of_date):
    """
    Summary:
        Returns the latest exchange rate for each currency pair on or before `as_of_date`.
        If no rate exists on or before `as_of_date` for a pair, falls back to the earliest rate after `as_of_date`.

    Returns:
        list of dict: Exchange rates with 'exchange_rate', 'currency1', and 'currency2'.
    """
    if isinstance(as_of_date, datetime.datetime):
        as_of_date = as_of_date.date()

    unique = {}
    ers_lte = ExchangeRate.objects.filter(date__lte=as_of_date).order_by(
        'currency1', 'currency2', '-date', '-active', '-id'
    ).values('exchange_rate', 'currency1', 'currency2')
    for rate in ers_lte:
        key = (rate['currency1'], rate['currency2'])
        if key not in unique:
            unique[key] = rate

    ers_gte = ExchangeRate.objects.filter(date__gt=as_of_date).order_by(
        'currency1', 'currency2', 'date', '-active', '-id'
    ).values('exchange_rate', 'currency1', 'currency2')
    for rate in ers_gte:
        key = (rate['currency1'], rate['currency2'])
        if key not in unique:
            unique[key] = rate

    return list(unique.values())

def convert_unrounded(amount, exchange_rate):
    """Converts an amount by dividing by exchange_rate without intermediate rounding."""
    return decimal.Decimal(amount) / decimal.Decimal(exchange_rate)

def convert(amount, exchange_rate):
    """
    Summary:
        Function that converts a given amount from one currency to another according to a given exchange rate.
        
    Parameters:
        amount (Decimal or float): The amount to be converted.
        exchange_rate (Decimal or float): The exchange rate to be used for the conversion.
        
    Returns:
        Decimal: The converted amount rounded to 2 decimal places.
    """
    return round(convert_unrounded(amount, exchange_rate), 2)

def _resolve_rate(from_currency_pk, to_currency_pk, exchange_rates):
    """
    Finds the divisor rate to convert from `from_currency_pk` to `to_currency_pk`
    (i.e., converted = amount / rate).
    """
    rate = next(
        (r['exchange_rate'] for r in exchange_rates
         if r['currency1'] == from_currency_pk and r['currency2'] == to_currency_pk),
        None
    )
    if rate is not None and rate != 0:
        return decimal.Decimal(rate)

    inverse = next(
        (r['exchange_rate'] for r in exchange_rates
         if r['currency1'] == to_currency_pk and r['currency2'] == from_currency_pk),
        None
    )
    if inverse is not None and inverse != 0:
        return decimal.Decimal(1) / decimal.Decimal(inverse)

    return decimal.Decimal(1)

def convert_all(amounts, main_currency_pk, exchange_rates=None):
    """
    Summary:
        Converts a list of amounts from their respective currencies to a main currency
        using provided or active exchange rates, summing unrounded values and rounding once at the end.
    """
    acc = decimal.Decimal('0')

    if exchange_rates is None:
        exchange_rates = get_current_exchange_rates()
    else:
        exchange_rates = list(exchange_rates)

    for amount in amounts:
        total = decimal.Decimal(amount['total'] or 0)
        if total == 0:
            continue
        if amount['currency'] != main_currency_pk:
            exchange_rate = _resolve_rate(amount['currency'], main_currency_pk, exchange_rates)
            acc += convert_unrounded(total, exchange_rate)
        else:
            acc += total

    return round(acc, 2)

def convert_each(amounts, main_currency_pk, exchange_rates=None):
    """
    Summary:
        Converts each item in a list of amounts from its respective currency to main_currency_pk
        using provided or active exchange rates.
    """
    if exchange_rates is None:
        exchange_rates = get_current_exchange_rates()
    else:
        exchange_rates = list(exchange_rates)

    new_amounts = []
    for amount in amounts:
        item = dict(amount)
        total = decimal.Decimal(item['total'] or 0)
        currency_pk = item['currency']
        if currency_pk != main_currency_pk and total != 0:
            exchange_rate = _resolve_rate(currency_pk, main_currency_pk, exchange_rates)
            item['total'] = convert(total, exchange_rate)
        else:
            item['total'] = round(total, 2)
        del item['currency']
        new_amounts.append(item)

    return new_amounts

def convert_transactions(transactions, main_currency_pk, exchange_rates = None):
    """
    Summary:
        Converts all transactions in a list from their respective currencies to a main currency using provided or default exchange rates.
        
    Parameters:
        transactions (list of dict): A list of dictionaries where each dictionary contains a 'from_account__currency' key.
        main_currency_pk (int): The primary key of the main currency to which all transactions will be converted.
        exchange_rates (queryset, optional): A queryset of exchange rates with 'exchange_rate', 'currency1', and 'currency2' fields. Defaults to None, in which case active exchange rates are fetched from the database.

    Returns:
        list of dict: A list of dictionaries with transactions converted to the main currency, each dictionary containing 'total' after conversion.
    """
    if not exchange_rates:
        exchange_rates = get_current_exchange_rates()
    
    new_transactions = []
    for transaction in transactions:
        new_transactions.append(transaction)
        if transaction['from_account__currency'] != main_currency_pk:
            exchange_rate = find_transaction_fitting_exchange_rate(
                transaction['from_account__currency'], main_currency_pk, transaction['date']
            )
            if not exchange_rate:
                exchange_rate = 1 / find_transaction_fitting_exchange_rate(
                    main_currency_pk, transaction['from_account__currency'], transaction['date']
                )
            
            new_transactions[-1]['mc_amount'] = convert(transaction['amount'], exchange_rate)
            del new_transactions[-1]['from_account__currency']
    
    return new_transactions

def calculate_percentage(current, comparison):
    """
    Summary:
        Calculates a percentage difference between two values.
        
    Parameters:
        current (float): The value to which the comparison is being made.
        comparison (float): The value against which the current is being compared.
        
    Returns:
        float or None: The percentage difference between the two values. If either value is zero, this function will return None.
    """
    
    try:
        percentage = round((current - comparison) /comparison * 100, 2)
    except:
        percentage = None
    
    return percentage

def find_transaction_fitting_exchange_rate(currency1, currency2, date):
    """
    Summary:
        Finds the exchange rate with the latest date that is earlier than or equal to the given date
        for a given currency pair. Falls back to the earliest rate after the given date if none exist earlier.
    """
    if not currency1 or not currency2:
        return None
    c1_pk = currency1.pk if hasattr(currency1, 'pk') else currency1
    c2_pk = currency2.pk if hasattr(currency2, 'pk') else currency2
    if c1_pk == c2_pk:
        return None

    if isinstance(date, datetime.datetime):
        date = date.date()

    rate = ExchangeRate.objects.filter(
        currency1_id=c1_pk, currency2_id=c2_pk,
        date__lte=date
    ).order_by('-date', '-active', '-id').first()
    if rate:
        return rate

    return ExchangeRate.objects.filter(
        currency1_id=c1_pk, currency2_id=c2_pk,
        date__gt=date
    ).order_by('date', '-active', '-id').first()

def scrape_bcv_rates():
    """
    Scrapes the official exchange rates from Banco Central de Venezuela (BCV).
    Returns a dict with 'success': True, 'date', 'dolar', 'euro', 'yuan', 'lira', 'rublo',
    or {'success': False, 'error': ...} upon failure.
    """
    import os
    bcv_verify = os.environ.get('BCV_CA_BUNDLE') or True

    def numero_mes(mes):
        meses = {
            'Enero': 1, 'Febrero': 2, 'Marzo': 3, 'Abril': 4,
            'Mayo': 5, 'Junio': 6, 'Julio': 7, 'Agosto': 8,
            'Septiembre': 9, 'Octubre': 10, 'Noviembre': 11, 'Diciembre': 12
        }
        return meses.get(mes, 1)

    def separar_fecha(fecha_str):
        try:
            parts = fecha_str[fecha_str.index(',') + 2:].replace('  ', ' ').strip().split(' ')
            day = parts[0]
            month = str(numero_mes(parts[1]))
            year = parts[2]
            return f"{year}-{int(month):02d}-{int(day):02d}"
        except Exception:
            return datetime.date.today().strftime('%Y-%m-%d')

    try:
        response = requests.get('https://www.bcv.org.ve/', verify=bcv_verify, timeout=10)
        if response.status_code != 200:
            return {'success': False, 'error': f'HTTP status {response.status_code}'}
        soup = BeautifulSoup(response.text, 'lxml')

        def get_currency_value(soup, currency_id):
            currency_div = soup.find('div', id=currency_id)
            if currency_div and currency_div.find('strong'):
                raw = currency_div.find('strong').text.strip()
                return round(float(raw.replace('.', '').replace(',', '.')), 6)
            return None

        valor_dolar = get_currency_value(soup, 'dolar')
        valor_euro = get_currency_value(soup, 'euro')
        valor_yuan = get_currency_value(soup, 'yuan')
        valor_lira = get_currency_value(soup, 'lira')
        valor_rublo = get_currency_value(soup, 'rublo')

        date_span = soup.find('span', class_='date-display-single')
        fecha = separar_fecha(date_span.text) if date_span else datetime.date.today().strftime('%Y-%m-%d')

        return {
            'success': True,
            'date': fecha,
            'dolar': valor_dolar,
            'euro': valor_euro,
            'yuan': valor_yuan,
            'lira': valor_lira,
            'rublo': valor_rublo,
        }
    except requests.exceptions.SSLError as e:
        return {'success': False, 'error': f'TLS verification failed ({e}). Configure BCV_CA_BUNDLE with the BCV CA certificate if needed.'}
    except Exception as e:
        return {'success': False, 'error': str(e)}

def get_new_exchange_rate():
        """
        Summary:
            Fetches the new exchange rate from a specified source, handling any SSL warnings, and processes the data to extract relevant information.

        Details:
            It disables SSL warnings for requests made to the BCV (Banco Central de Venezuela) site and provides utility functions to map month names to numbers and to parse date strings.

        Parameters:
            None

        Returns:
            None
        """

        # Uses system CA certificates (or BCV_CA_BUNDLE env var if configured)

        def numero_mes(mes):
            if mes == 'Diciembre':
                return 12
            elif mes == 'Noviembre':
                return 11
            elif mes == 'Octubre':
                return 10
            elif mes == 'Septiembre':
                return 9
            elif mes == 'Octubre':
                return 8
            elif mes == 'Julio':
                return 7
            elif mes == 'Junio':
                return 6
            elif mes == 'Mayo':
                return 5
            elif mes == 'Abril':
                return 4
            elif mes == 'Marzo':
                return 3
            elif mes == 'Febrero':
                return 2
            else:
                return 1

        def separar_fecha(fecha):
            fecha = fecha[fecha.index(',') + 2:]
            fecha = fecha.replace('  ', ' ').split(' ')[::-1]
            fecha[1] = str(numero_mes(fecha[1]))
            return '-'.join(fecha)

        import os
        bcv_verify = os.environ.get('BCV_CA_BUNDLE') or True

        response = ''
        while response == '':
            try:
                response = requests.get('https://www.bcv.org.ve/', verify=bcv_verify, timeout=10)
                break
            except Exception as e:
                return None

        content = response.text
        soup = BeautifulSoup(content, 'lxml')

        def get_currency_value(soup, currency_id):
            currency_div = soup.find('div', id=currency_id)
            if currency_div and currency_div.find('strong'):
                raw = currency_div.find('strong').text.strip()
                return round(float(raw.replace('.', '').replace(',', '.')), 6)
            return None

        valor_dolar = get_currency_value(soup, 'dolar')
        valor_euro = get_currency_value(soup, 'euro')
        valor_yuan = get_currency_value(soup, 'yuan')
        valor_lira = get_currency_value(soup, 'lira')
        valor_rublo = get_currency_value(soup, 'rublo')

        fecha = separar_fecha(soup.find('span', class_='date-display-single').text)

        currencies = Currency.objects.all()
        dolar = currencies.get(pk=1)
        euro = currencies.get(pk=2)
        ves = currencies.get(pk=3)
        yuan = currencies.get(pk=4)
        lira = currencies.get(pk=5)
        rublo = currencies.get(pk=6)

        with transaction.atomic():
            exchange_rate_pairs = [
                (ves, dolar, valor_dolar),
                (ves, euro, valor_euro),
                (ves, yuan, valor_yuan),
                (ves, lira, valor_lira),
                (ves, rublo, valor_rublo),
                (dolar, ves, 1 / valor_dolar),
                (dolar, euro, valor_euro / valor_dolar),
                (dolar, yuan, valor_yuan / valor_dolar),
                (dolar, lira, valor_lira / valor_dolar),
                (dolar, rublo, valor_rublo / valor_dolar),
                (euro, dolar, valor_dolar / valor_euro),
                (euro, ves, 1 / valor_euro),
                (euro, yuan, valor_yuan / valor_euro),
                (euro, lira, valor_lira / valor_euro),
                (euro, rublo, valor_rublo / valor_euro),
                (yuan, ves, 1 / valor_yuan),
                (yuan, dolar, valor_dolar / valor_yuan),
                (yuan, euro, valor_euro / valor_yuan),
                (yuan, lira, valor_lira / valor_yuan),
                (yuan, rublo, valor_rublo / valor_yuan),
                (lira, ves, 1 / valor_lira),
                (lira, dolar, valor_dolar / valor_lira),
                (lira, euro, valor_euro / valor_lira),
                (lira, yuan, valor_yuan / valor_lira),
                (lira, rublo, valor_rublo / valor_lira),
                (rublo, ves, 1 / valor_rublo),
                (rublo, dolar, valor_dolar / valor_rublo),
                (rublo, euro, valor_euro / valor_rublo),
                (rublo, yuan, valor_yuan / valor_rublo),
                (rublo, lira, valor_lira / valor_rublo),
            ]
            for currency1, currency2, rate in exchange_rate_pairs:
                if not ExchangeRate.objects.filter(currency1=currency1, currency2=currency2, date__gte=datetime.date.today(), active=True).exists():
                    ExchangeRate.objects.filter(currency1=currency1, currency2=currency2, active=True).update(active=False)
                    ExchangeRate.objects.create(currency1=currency1, currency2=currency2, exchange_rate=rate, date=fecha)

def convert_all_transactions_amounts_to_main_currency_precisely(transactions, main_currency):
    """
    Summary:
        Converts the amounts of all given transactions to the given main currency using each
        transaction's historical exchange rate (falling back to the closest rate on or before the
        transaction date, then the earliest rate after the date).
        Does not mutate caller dicts; sums unrounded Decimal values and rounds once at the end.
    """
    transactions = list(transactions)
    if not transactions:
        return decimal.Decimal('0.00')

    main_currency_pk = main_currency.pk if hasattr(main_currency, 'pk') else main_currency

    er_ids = [tx['exchange_rate'] for tx in transactions if tx.get('exchange_rate')]
    exchange_rates_by_id = {
        rate['id']: rate
        for rate in ExchangeRate.objects.filter(id__in=er_ids).values('id', 'exchange_rate', 'currency1', 'currency2')
    } if er_ids else {}

    total = decimal.Decimal('0')
    for tx in transactions:
        tx_amount = decimal.Decimal(tx['amount'] or 0)
        if tx_amount == 0:
            continue

        tx_currency = tx.get('from_account__currency')
        if not tx_currency or tx_currency == main_currency_pk:
            total += tx_amount
            continue

        tx_date = tx['date'].date() if isinstance(tx['date'], datetime.datetime) else tx['date']
        exchange_rate = None

        er_id = tx.get('exchange_rate')
        if er_id and er_id in exchange_rates_by_id:
            rate_row = exchange_rates_by_id[er_id]
            if rate_row['currency1'] == tx_currency and rate_row['currency2'] == main_currency_pk:
                exchange_rate = decimal.Decimal(rate_row['exchange_rate'])
            elif rate_row['currency1'] == main_currency_pk and rate_row['currency2'] == tx_currency and rate_row['exchange_rate']:
                exchange_rate = decimal.Decimal(1) / decimal.Decimal(rate_row['exchange_rate'])

        if not exchange_rate:
            direct = find_transaction_fitting_exchange_rate(tx_currency, main_currency_pk, tx_date)
            if direct and direct.exchange_rate:
                exchange_rate = decimal.Decimal(direct.exchange_rate)
            else:
                inverse = find_transaction_fitting_exchange_rate(main_currency_pk, tx_currency, tx_date)
                if inverse and inverse.exchange_rate:
                    exchange_rate = decimal.Decimal(1) / decimal.Decimal(inverse.exchange_rate)

        if exchange_rate and exchange_rate != 0:
            total += convert_unrounded(tx_amount, exchange_rate)
        else:
            total += tx_amount

    return round(total, 2)

def figures_size(amount):
    """
    Summary:
        Calculates the size of a given amount in terms of the number of figures it has.

    Parameters:
        amount (float): The amount to calculate the size of.

    Returns:
        str: The size of the amount as a string, which can be '1 low figure', '2 low figures', '1 medium figure', '2 medium figures', '1 high figure', '2 high figures', etc.
    """
    nfigures = len(str(abs(int(amount)))) if amount >= 1 else 0

    if(amount < 1):
        amount *= 100

    LOW_MAX = 3.5*10**(nfigures-1) if nfigures > 0 else 35
    MEDIUM_MAX = 6.5*10**(nfigures-1) if nfigures > 0 else 65

    if((amount <= LOW_MAX)):
        return f"{nfigures} low figure{'s' if nfigures != 1 else ''}"
    elif(amount > LOW_MAX and amount <= MEDIUM_MAX):
        return f"{nfigures} medium figure{'s' if nfigures != 1 else ''}"
    else:
        return f"{nfigures} high figure{'s' if nfigures != 1 else ''}"

def update_tag_history(tag, year=None, month=None):
    """
    Summary:
        Updates the history of a given tag, tracking both the assigned balance and spent amount.

    Parameters:
        tag (Tag or UUID or str): The tag to update.
        year (int, optional): The year to update. Defaults to current year.
        month (int, optional): The month to update. Defaults to current month.

    Returns:
        TagHistory: The updated or created TagHistory instance.
    """
    now = datetime.datetime.now()
    current_year, current_month = now.year, now.month
    is_current = (year is None and month is None) or (year == current_year and month == current_month)

    if year is None:
        year = current_year
    if month is None:
        month = current_month

    if not isinstance(tag, Tag):
        tag = Tag.objects.get(pk=tag)

    tag_history, _ = TagHistory.objects.get_or_create(
        tag=tag,
        year=year,
        month=month,
        defaults={'amount': decimal.Decimal('0.00'), 'spent': decimal.Decimal('0.00')}
    )

    if is_current:
        total_assigned = convert_all(
            tag.money_tags.filter(account__visible=True).values(currency=F('account__currency')).annotate(total=Sum('amount')),
            tag.user.main_currency.currency.pk,
            exchange_rates=get_current_exchange_rates(),
        )
        tag_history.amount = total_assigned

    spent_txs = tag.transactions.filter(
        date__year=year,
        date__month=month,
        transaction_type='-',
        hold=False,
        internal=False,
        opening=False,
    ).exclude(from_account__visible=False)
    if spent_txs.exists():
        total_spent = convert_all_transactions_amounts_to_main_currency_precisely(
            spent_txs.values(
                'amount', 'from_account__currency', 'date', 'exchange_rate'
            ),
            tag.user.main_currency.currency.pk
        )
    else:
        total_spent = decimal.Decimal('0.00')

    tag_history.spent = round(decimal.Decimal(total_spent), 2)
    tag_history.save()
    return tag_history