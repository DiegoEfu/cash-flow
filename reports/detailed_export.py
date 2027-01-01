"""
Detailed per-transaction export generators (PDF & XLSX) for any custom date range.
Designed for external analysis: includes every individual movement with native currency,
historical exchange rate, main-currency equivalent, signed amount, tag, and flags.
"""
from decimal import Decimal
from io import BytesIO
from xml.sax.saxutils import escape as xml_escape
import datetime

from django.db.models import Q
from django.http import HttpResponse
from django.shortcuts import get_object_or_404
from django.utils.translation import gettext as _

from reportlab.lib import colors
from reportlab.lib.pagesizes import A4, landscape
from reportlab.lib.styles import ParagraphStyle
from reportlab.lib.units import cm
from reportlab.platypus import Paragraph, SimpleDocTemplate, Spacer, Table, TableStyle

from core.models import Account, ExchangeRate, Tag, Transaction
from core.utils import find_transaction_fitting_exchange_rate
from reports.xlsx_writer import SimpleXlsxBuilder


def _parse_date(val: str, is_end: bool = False):
    if not val:
        return None
    s = val.strip()
    for fmt in ('%Y-%m-%dT%H:%M', '%Y-%m-%d %H:%M:%S', '%Y-%m-%d %H:%M', '%Y-%m-%d'):
        try:
            dt = datetime.datetime.strptime(s, fmt)
            if fmt == '%Y-%m-%d' and is_end:
                dt = dt.replace(hour=23, minute=59, second=59, microsecond=999999)
            return dt
        except ValueError:
            continue
    return None


def _build_converter(transactions, main_currency_pk):
    er_ids = [tx.exchange_rate_id for tx in transactions if tx.exchange_rate_id]
    er_map = {
        row['id']: row
        for row in ExchangeRate.objects.filter(id__in=er_ids).values('id', 'exchange_rate', 'currency1', 'currency2')
    } if er_ids else {}
    fallback_cache = {}

    def convert(tx):
        amount = Decimal(tx.amount or 0)
        tx_currency = tx.from_account.currency_id if tx.from_account_id else main_currency_pk
        if tx_currency == main_currency_pk:
            return amount, Decimal('1')

        rate = None
        if tx.exchange_rate_id and tx.exchange_rate_id in er_map:
            row = er_map[tx.exchange_rate_id]
            if row['currency1'] == tx_currency and row['currency2'] == main_currency_pk:
                rate = Decimal(row['exchange_rate'])
            elif row['currency1'] == main_currency_pk and row['currency2'] == tx_currency and row['exchange_rate']:
                rate = Decimal('1') / Decimal(row['exchange_rate'])

        if not rate:
            tx_date = tx.date.date() if isinstance(tx.date, datetime.datetime) else tx.date
            cache_key = (tx_currency, tx_date)
            if cache_key not in fallback_cache:
                direct = find_transaction_fitting_exchange_rate(tx_currency, main_currency_pk, tx_date)
                if direct and direct.exchange_rate:
                    fallback_cache[cache_key] = Decimal(direct.exchange_rate)
                else:
                    inv = find_transaction_fitting_exchange_rate(main_currency_pk, tx_currency, tx_date)
                    fallback_cache[cache_key] = (Decimal('1') / Decimal(inv.exchange_rate)) if (inv and inv.exchange_rate) else Decimal('1')
            rate = fallback_cache[cache_key]

        mc_val = (amount / rate) if rate else amount
        return mc_val, (rate or Decimal('1'))

    return convert


def build_detailed_transactions_dataset(request):
    today = datetime.date.today()
    main_currency = request.user.main_currency.currency
    main_currency_pk = main_currency.pk

    date_from = _parse_date(request.GET.get('date_from'), is_end=False)
    date_until = _parse_date(request.GET.get('date_until'), is_end=True)

    # Support shortcut year/month params (e.g., direct links from report pages)
    if not date_from and not date_until:
        y_param = request.GET.get('year')
        m_param = request.GET.get('month')
        mode_param = request.GET.get('mode')
        if y_param and y_param.isdigit():
            y = int(y_param)
            if mode_param == 'year' or not m_param:
                date_from = datetime.datetime(y, 1, 1, 0, 0, 0)
                date_until = datetime.datetime(y, 12, 31, 23, 59, 59, 999999)
            elif m_param.isdigit() and 1 <= int(m_param) <= 12:
                import calendar
                m = int(m_param)
                last_day = calendar.monthrange(y, m)[1]
                date_from = datetime.datetime(y, m, 1, 0, 0, 0)
                date_until = datetime.datetime(y, m, last_day, 23, 59, 59, 999999)

    if not date_from:
        date_from = datetime.datetime(today.year, today.month, 1, 0, 0, 0)
    if not date_until:
        date_until = datetime.datetime(today.year, today.month, today.day, 23, 59, 59, 999999)

    account_param = (request.GET.get('account') or '').strip()
    tag_param = (request.GET.get('tag') or '').strip()
    tx_type = (request.GET.get('transaction_type') or request.GET.get('type') or 'all').strip()
    if tx_type not in ('all', '+', '-'):
        tx_type = 'all'

    flags_explicit = 'submitted' in request.GET
    if flags_explicit:
        include_internal = request.GET.get('include_internal') == 'on'
        include_hold = request.GET.get('include_hold') == 'on'
        include_opening = request.GET.get('include_opening') == 'on'
    else:
        include_internal = request.GET.get('include_internal', 'on') == 'on'
        include_hold = request.GET.get('include_hold', 'on') == 'on'
        include_opening = request.GET.get('include_opening', 'on') == 'on'

    qs = Transaction.objects.select_related(
        'from_account', 'from_account__currency', 'tag', 'exchange_rate'
    ).filter(
        Q(from_account__owner=request.user) | Q(user=request.user),
        date__gte=date_from,
        date__lte=date_until,
    ).exclude(from_account__visible=False)

    account_label = _('All Visible Accounts')
    if account_param == '__none__':
        qs = qs.filter(from_account__isnull=True)
        account_label = _('(No Account / Reconciliation)')
    elif account_param:
        acc_obj = get_object_or_404(Account, pk=account_param, owner=request.user)
        qs = qs.filter(from_account=acc_obj)
        account_label = f'{acc_obj.name} ({acc_obj.currency.code})'

    tag_label = _('All Tags')
    if tag_param == '__none__':
        qs = qs.filter(tag__isnull=True)
        tag_label = _('(Untagged)')
    elif tag_param:
        tag_obj = get_object_or_404(Tag, pk=tag_param, user=request.user)
        qs = qs.filter(tag=tag_obj)
        tag_label = tag_obj.name

    if tx_type in ('+', '-'):
        qs = qs.filter(transaction_type=tx_type)
    if not include_internal:
        qs = qs.filter(internal=False)
    if not include_hold:
        qs = qs.filter(hold=False)
    if not include_opening:
        qs = qs.filter(opening=False)

    tx_list = list(qs.order_by('date', 'id'))
    convert = _build_converter(tx_list, main_currency_pk)

    rows = []
    total_income = Decimal('0')
    total_expense = Decimal('0')
    ext_income = Decimal('0')
    ext_expense = Decimal('0')
    internal_count = 0
    internal_vol = Decimal('0')
    hold_count = 0
    hold_vol = Decimal('0')
    opening_count = 0
    opening_vol = Decimal('0')

    by_account = {}
    by_tag = {}

    for tx in tx_list:
        mc_raw, rate_used = convert(tx)
        mc_rounded = round(mc_raw, 2)
        is_inc = tx.transaction_type == '+'
        signed_mc = mc_rounded if is_inc else -mc_rounded

        acc_name = tx.from_account.name if tx.from_account_id else _('(No Account / Reconciliation)')
        orig_curr = tx.from_account.currency.code if tx.from_account_id else main_currency.code
        tag_name = tx.tag.name if tx.tag_id else _('(Untagged)')

        if is_inc:
            total_income += mc_raw
        else:
            total_expense += mc_raw

        if tx.internal:
            internal_count += 1
            internal_vol += mc_raw
        if tx.hold:
            hold_count += 1
            hold_vol += mc_raw
        if tx.opening:
            opening_count += 1
            opening_vol += mc_raw
        if not tx.internal and not tx.hold and not tx.opening:
            if is_inc:
                ext_income += mc_raw
            else:
                ext_expense += mc_raw

        acc_bucket = by_account.setdefault((acc_name, orig_curr), {'count': 0, 'in': Decimal('0'), 'out': Decimal('0')})
        acc_bucket['count'] += 1
        if is_inc:
            acc_bucket['in'] += mc_raw
        else:
            acc_bucket['out'] += mc_raw

        tag_bucket = by_tag.setdefault(tag_name, {'count': 0, 'in': Decimal('0'), 'out': Decimal('0')})
        tag_bucket['count'] += 1
        if is_inc:
            tag_bucket['in'] += mc_raw
        else:
            tag_bucket['out'] += mc_raw

        rows.append({
            'id': str(tx.pk),
            'date': tx.date.strftime('%Y-%m-%d %H:%M'),
            'date_short': tx.date.strftime('%Y-%m-%d'),
            'account': acc_name,
            'tag': tag_name,
            'tx_type': tx.transaction_type,
            'type_label': _('Income') if is_inc else _('Expense'),
            'origin_label': _('Internal') if tx.internal else _('External'),
            'internal': tx.internal,
            'hold': tx.hold,
            'opening': tx.opening,
            'orig_currency': orig_curr,
            'orig_amount': round(Decimal(tx.amount or 0), 2),
            'rate': None if orig_curr == main_currency.code else round(rate_used, 6),
            'mc_amount': mc_rounded,
            'signed_mc': signed_mc,
            'reference': tx.reference or '',
            'description': tx.description or '',
        })

    return {
        'user_name': request.user.get_full_name() or request.user.username or request.user.email,
        'main_currency': main_currency.code,
        'date_from_str': date_from.strftime('%Y-%m-%d'),
        'date_until_str': date_until.strftime('%Y-%m-%d'),
        'account_label': account_label,
        'tag_label': tag_label,
        'tx_type': tx_type,
        'include_internal': include_internal,
        'include_hold': include_hold,
        'include_opening': include_opening,
        'rows': rows,
        'count': len(rows),
        'total_income': round(total_income, 2),
        'total_expense': round(total_expense, 2),
        'net_flow': round(total_income - total_expense, 2),
        'ext_income': round(ext_income, 2),
        'ext_expense': round(ext_expense, 2),
        'ext_net_flow': round(ext_income - ext_expense, 2),
        'internal_count': internal_count,
        'internal_vol': round(internal_vol, 2),
        'hold_count': hold_count,
        'hold_vol': round(hold_vol, 2),
        'opening_count': opening_count,
        'opening_vol': round(opening_vol, 2),
        'by_account': sorted(by_account.items(), key=lambda kv: kv[1]['in'] + kv[1]['out'], reverse=True),
        'by_tag': sorted(by_tag.items(), key=lambda kv: kv[1]['in'] + kv[1]['out'], reverse=True),
        'generated_at': datetime.datetime.now().strftime('%Y-%m-%d %H:%M'),
    }


def generate_detailed_transactions_xlsx(dataset: dict) -> HttpResponse:
    mc = dataset['main_currency']
    wb = SimpleXlsxBuilder()

    # Sheet 1: Transactions (full raw detail for pivot tables / external analysis)
    headers = [
        'ID', _('Date'), _('Account'), _('Tag'), _('Type'), _('Origin'),
        _('On Hold'), _('Opening'), _('Orig. Currency'), _('Orig. Amount'),
        _('Exchange Rate'), _('Amount (%(code)s)') % {'code': mc}, _('Signed Amount (%(code)s)') % {'code': mc},
        _('Reference'), _('Description'),
    ]
    yes_str = _('Yes')
    no_str = _('No')
    filter_desc = (
        f"{_('Period')}: {dataset['date_from_str']} → {dataset['date_until_str']}  |  "
        f"{_('Account')}: {dataset['account_label']}  |  {_('Tag')}: {dataset['tag_label']}  |  "
        f"{_('Internal')}: {yes_str if dataset['include_internal'] else no_str}  |  "
        f"{_('On Hold')}: {yes_str if dataset['include_hold'] else no_str}  |  "
        f"{_('Opening')}: {yes_str if dataset['include_opening'] else no_str}  |  "
        f"{_('Base currency')}: {mc}  |  {_('Generated')}: {dataset['generated_at']}"
    )

    tx_rows = [
        {'height': 26, 'cells': [(_("CashFlow — Detailed Transactions Report (%(d1)s to %(d2)s)") % {'d1': dataset['date_from_str'], 'd2': dataset['date_until_str']}, 1, 'str')]},
        {'height': 18, 'cells': [(filter_desc, 2, 'str')]},
        {'height': 6, 'cells': []},
        {'height': 24, 'cells': [(h, 3, 'str') for h in headers]},
    ]

    first_data_row = 5
    for idx, r in enumerate(dataset['rows']):
        alt = (idx % 2 == 1)
        st_txt = 5 if alt else 4
        st_ctr = 18 if alt else 17
        st_num = 7 if alt else 6
        st_rate = 9 if alt else 8
        st_signed = 15 if r['tx_type'] == '+' else 16

        tx_rows.append([
            (r['id'], st_txt, 'str'),
            (r['date'], st_ctr, 'str'),
            (r['account'], st_txt, 'str'),
            (r['tag'], st_txt, 'str'),
            (r['type_label'], st_ctr, 'str'),
            (r['origin_label'], st_ctr, 'str'),
            (yes_str if r['hold'] else no_str, st_ctr, 'str'),
            (yes_str if r['opening'] else no_str, st_ctr, 'str'),
            (r['orig_currency'], st_ctr, 'str'),
            (float(r['orig_amount']), st_num, 'num'),
            (float(r['rate']) if r['rate'] is not None else '', st_rate, 'num' if r['rate'] is not None else 'str'),
            (float(r['mc_amount']), st_num, 'num'),
            (float(r['signed_mc']), st_signed, 'num'),
            (r['reference'], st_ctr, 'str'),
            (r['description'], st_txt, 'str'),
        ])

    last_data_row = first_data_row + len(dataset['rows']) - 1
    if dataset['rows']:
        tx_rows.append({
            'height': 22,
            'cells': [
                (_("TOTAL (%(count)s transactions)") % {'count': dataset['count']}, 12, 'str'),
                ('', 12, 'str'), ('', 12, 'str'), ('', 12, 'str'),
                ('', 12, 'str'), ('', 12, 'str'), ('', 12, 'str'),
                ('', 12, 'str'), ('', 12, 'str'), ('', 12, 'str'), ('', 12, 'str'),
                (f"SUM(L{first_data_row}:L{last_data_row})", 13, 'formula'),
                (f"SUM(M{first_data_row}:M{last_data_row})", 13, 'formula'),
                ('', 12, 'str'), ('', 12, 'str'),
            ],
        })
        autofilter = f"A4:O{last_data_row}"
    else:
        tx_rows.append([(_('No transactions found for the selected filters.'), 2, 'str')])
        autofilter = "A4:O4"

    wb.add_sheet(
        _('Transactions'),
        tx_rows,
        col_widths=[14, 18, 22, 18, 10, 10, 9, 9, 12, 14, 13, 14, 16, 18, 38],
        freeze_row=4,
        autofilter_range=autofilter,
        merges=['A1:O1', 'A2:O2'],
    )

    # Sheet 2: Summary (KPIs + breakdown by Account and Tag)
    sum_rows = [
        {'height': 26, 'cells': [(_("Summary — %(d1)s to %(d2)s (%(mc)s)") % {'d1': dataset['date_from_str'], 'd2': dataset['date_until_str'], 'mc': mc}, 1, 'str')]},
        {'height': 18, 'cells': [(_("Generated by %(user)s on %(date)s") % {'user': dataset['user_name'], 'date': dataset['generated_at']}, 2, 'str')]},
        {'height': 8, 'cells': []},
        {'height': 20, 'cells': [(_('Period KPIs'), 14, 'str'), ('', 14, 'str'), ('', 14, 'str')]},
        [(_('Metric'), 3, 'str'), (_('Amount (%(code)s)') % {'code': mc}, 3, 'str'), (_('Count'), 3, 'str')],
        [(_('All Income (+)'), 4, 'str'), (float(dataset['total_income']), 15, 'num'), ('', 10, 'str')],
        [(_('All Expenses (-)'), 5, 'str'), (float(dataset['total_expense']), 16, 'num'), ('', 11, 'str')],
        [(_('Net Cash Flow (All)'), 12, 'str'), (float(dataset['net_flow']), 13, 'num'), (dataset['count'], 10, 'num')],
        [(_('Effective External Income'), 4, 'str'), (float(dataset['ext_income']), 6, 'num'), ('', 10, 'str')],
        [(_('Effective External Expenses'), 5, 'str'), (float(dataset['ext_expense']), 7, 'num'), ('', 11, 'str')],
        [(_('Effective External Net Flow'), 12, 'str'), (float(dataset['ext_net_flow']), 13, 'num'), ('', 10, 'str')],
        [(_('Internal Transfers Volume'), 4, 'str'), (float(dataset['internal_vol']), 6, 'num'), (dataset['internal_count'], 10, 'num')],
        [(_('On Hold Volume'), 5, 'str'), (float(dataset['hold_vol']), 7, 'num'), (dataset['hold_count'], 11, 'num')],
        [(_('Opening Balances Volume'), 4, 'str'), (float(dataset['opening_vol']), 6, 'num'), (dataset['opening_count'], 10, 'num')],
        {'height': 10, 'cells': []},
        {'height': 20, 'cells': [(_('Breakdown by Account'), 14, 'str'), ('', 14, 'str'), ('', 14, 'str'), ('', 14, 'str'), ('', 14, 'str'), ('', 14, 'str')]},
        [(_('Account'), 3, 'str'), (_('Currency'), 3, 'str'), (_('Txs'), 3, 'str'), (f"{_('Income')} ({mc})", 3, 'str'), (f"{_('Expenses')} ({mc})", 3, 'str'), (f"{_('Net Flow')} ({mc})", 3, 'str')],
    ]
    for idx, ((aname, acurr), b) in enumerate(dataset['by_account']):
        alt = (idx % 2 == 1)
        inc_v = round(b['in'], 2)
        out_v = round(b['out'], 2)
        net_v = round(b['in'] - b['out'], 2)
        sum_rows.append([
            (aname, 5 if alt else 4, 'str'),
            (acurr, 18 if alt else 17, 'str'),
            (b['count'], 11 if alt else 10, 'num'),
            (float(inc_v), 7 if alt else 6, 'num'),
            (float(out_v), 7 if alt else 6, 'num'),
            (float(net_v), 15 if net_v >= 0 else 16, 'num'),
        ])

    sum_rows.append({'height': 10, 'cells': []})
    tag_sec_row = len(sum_rows) + 1
    sum_rows.append({'height': 20, 'cells': [(_('Breakdown by Tag'), 14, 'str'), ('', 14, 'str'), ('', 14, 'str'), ('', 14, 'str'), ('', 14, 'str')]})
    sum_rows.append([(_('Tag'), 3, 'str'), (_('Txs'), 3, 'str'), (f"{_('Income')} ({mc})", 3, 'str'), (f"{_('Expenses')} ({mc})", 3, 'str'), (f"{_('Net Flow')} ({mc})", 3, 'str')])
    for idx, (tname, b) in enumerate(dataset['by_tag']):
        alt = (idx % 2 == 1)
        inc_v = round(b['in'], 2)
        out_v = round(b['out'], 2)
        net_v = round(b['in'] - b['out'], 2)
        sum_rows.append([
            (tname, 5 if alt else 4, 'str'),
            (b['count'], 11 if alt else 10, 'num'),
            (float(inc_v), 7 if alt else 6, 'num'),
            (float(out_v), 7 if alt else 6, 'num'),
            (float(net_v), 15 if net_v >= 0 else 16, 'num'),
        ])

    wb.add_sheet(
        _('Summary'),
        sum_rows,
        col_widths=[28, 12, 16, 16, 16, 16],
        freeze_row=0,
        merges=['A1:F1', 'A2:F2', 'A4:C4', 'A16:F16', f'A{tag_sec_row}:E{tag_sec_row}'],
    )

    filename = f"transactions_{dataset['date_from_str']}_to_{dataset['date_until_str']}.xlsx"
    response = HttpResponse(
        wb.to_bytes(),
        content_type='application/vnd.openxmlformats-officedocument.spreadsheetml.sheet',
    )
    response['Content-Disposition'] = f'attachment; filename="{filename}"'
    return response


def generate_detailed_transactions_pdf(dataset: dict) -> HttpResponse:
    buf = BytesIO()
    page_size = landscape(A4)
    doc = SimpleDocTemplate(
        buf,
        pagesize=page_size,
        leftMargin=1.0 * cm,
        rightMargin=1.0 * cm,
        topMargin=1.5 * cm,
        bottomMargin=1.3 * cm,
        title=f"Detailed Transactions {dataset['date_from_str']} to {dataset['date_until_str']}",
    )

    mc = dataset['main_currency']
    title_style = ParagraphStyle('t', fontName='Helvetica-Bold', fontSize=14, textColor=colors.HexColor('#0F172A'), leading=17)
    meta_style = ParagraphStyle('m', fontName='Helvetica', fontSize=7.5, textColor=colors.HexColor('#475569'), leading=10)
    cell_style = ParagraphStyle('c', fontName='Helvetica', fontSize=6.8, textColor=colors.HexColor('#1F2937'), leading=8.5)
    cell_bold_g = ParagraphStyle('cg', fontName='Helvetica-Bold', fontSize=6.8, textColor=colors.HexColor('#15803D'), leading=8.5, alignment=2)
    cell_bold_r = ParagraphStyle('cr', fontName='Helvetica-Bold', fontSize=6.8, textColor=colors.HexColor('#B91C1C'), leading=8.5, alignment=2)
    cell_right = ParagraphStyle('crt', fontName='Helvetica', fontSize=6.8, textColor=colors.HexColor('#1F2937'), leading=8.5, alignment=2)
    cell_ctr = ParagraphStyle('cc', fontName='Helvetica', fontSize=6.6, textColor=colors.HexColor('#1F2937'), leading=8.5, alignment=1)
    hdr_style = ParagraphStyle('h', fontName='Helvetica-Bold', fontSize=7.0, textColor=colors.white, leading=9, alignment=1)

    yes_str = _('Yes')
    no_str = _('No')
    elements = [
        Paragraph(xml_escape(_("CashFlow — Detailed Transactions Report (%(d1)s to %(d2)s)") % {'d1': dataset['date_from_str'], 'd2': dataset['date_until_str']}), title_style),
        Spacer(1, 3),
        Paragraph(
            f"{_('User')}: <b>{xml_escape(dataset['user_name'])}</b> &nbsp;|&nbsp; "
            f"{_('Account')}: <b>{xml_escape(dataset['account_label'])}</b> &nbsp;|&nbsp; "
            f"{_('Tag')}: <b>{xml_escape(dataset['tag_label'])}</b> &nbsp;|&nbsp; "
            f"{_('Internal')}: {yes_str if dataset['include_internal'] else no_str} &nbsp;|&nbsp; "
            f"{_('On Hold')}: {yes_str if dataset['include_hold'] else no_str} &nbsp;|&nbsp; "
            f"{_('Opening')}: {yes_str if dataset['include_opening'] else no_str} &nbsp;|&nbsp; "
            f"{_('Base')}: <b>{mc}</b> &nbsp;|&nbsp; {_('Generated')}: {dataset['generated_at']}",
            meta_style,
        ),
        Spacer(1, 8),
    ]

    # Top KPI summary bar (total usable width ~27.7 cm)
    kpi_data = [
        [
            Paragraph(_('Transactions'), hdr_style),
            Paragraph(f"{_('All Income (+)')} ({mc})", hdr_style),
            Paragraph(f"{_('All Expenses (-)')} ({mc})", hdr_style),
            Paragraph(f"{_('Net Flow (All)')} ({mc})", hdr_style),
            Paragraph(f"{_('Ext. Net Flow')} ({mc})", hdr_style),
            Paragraph(f"{_('Internal Vol.')} ({mc})", hdr_style),
        ],
        [
            Paragraph(f"<b>{dataset['count']}</b>", cell_ctr),
            Paragraph(f"<b>+{dataset['total_income']:,.2f}</b>", ParagraphStyle('k1', parent=cell_ctr, textColor=colors.HexColor('#15803D'))),
            Paragraph(f"<b>-{dataset['total_expense']:,.2f}</b>", ParagraphStyle('k2', parent=cell_ctr, textColor=colors.HexColor('#B91C1C'))),
            Paragraph(f"<b>{dataset['net_flow']:+,.2f}</b>", ParagraphStyle('k3', parent=cell_ctr, textColor=colors.HexColor('#15803D' if dataset['net_flow'] >= 0 else '#B91C1C'))),
            Paragraph(f"<b>{dataset['ext_net_flow']:+,.2f}</b>", cell_ctr),
            Paragraph(f"{dataset['internal_vol']:,.2f} ({dataset['internal_count']})", cell_ctr),
        ],
    ]
    kpi_table = Table(kpi_data, colWidths=[3.0 * cm, 4.9 * cm, 4.9 * cm, 4.9 * cm, 4.9 * cm, 5.1 * cm])
    kpi_table.setStyle(TableStyle([
        ('BACKGROUND', (0, 0), (-1, 0), colors.HexColor('#1E3A5F')),
        ('BACKGROUND', (0, 1), (-1, 1), colors.HexColor('#F1F5F9')),
        ('GRID', (0, 0), (-1, -1), 0.5, colors.HexColor('#CBD5E1')),
        ('TOPPADDING', (0, 0), (-1, -1), 4),
        ('BOTTOMPADDING', (0, 0), (-1, -1), 4),
        ('VALIGN', (0, 0), (-1, -1), 'MIDDLE'),
    ]))
    elements.append(kpi_table)
    elements.append(Spacer(1, 10))

    if not dataset['rows']:
        elements.append(Paragraph(_('No transactions found for the selected period and filters.'), meta_style))
    else:
        col_widths = [
            2.2 * cm,  # Date
            3.3 * cm,  # Account
            2.5 * cm,  # Tag
            5.7 * cm,  # Description
            1.4 * cm,  # Type
            2.1 * cm,  # Flags
            2.6 * cm,  # Orig Amount
            1.7 * cm,  # Rate
            2.6 * cm,  # MC Amount
            3.6 * cm,  # Reference
        ]
        table_data = [[
            Paragraph(_('Date'), hdr_style),
            Paragraph(_('Account'), hdr_style),
            Paragraph(_('Tag'), hdr_style),
            Paragraph(_('Description'), hdr_style),
            Paragraph(_('Type'), hdr_style),
            Paragraph(_('Flags'), hdr_style),
            Paragraph(_('Orig. Amount'), hdr_style),
            Paragraph(_('Rate'), hdr_style),
            Paragraph(_('Amount (%(code)s)') % {'code': mc}, hdr_style),
            Paragraph(_('Reference'), hdr_style),
        ]]

        for r in dataset['rows']:
            flags = [r['origin_label'][:3]]
            if r['hold']:
                flags.append(_('Hold'))
            if r['opening']:
                flags.append(_('Open'))
            flag_str = ' / '.join(flags)

            amt_style = cell_bold_g if r['tx_type'] == '+' else cell_bold_r
            sign = '+' if r['tx_type'] == '+' else '-'
            rate_str = f"{r['rate']:.4f}" if r['rate'] is not None else '1.0000'

            table_data.append([
                Paragraph(r['date'], cell_ctr),
                Paragraph(xml_escape(r['account']), cell_style),
                Paragraph(xml_escape(r['tag']), cell_style),
                Paragraph(xml_escape(r['description'] or '-'), cell_style),
                Paragraph(r['type_label'], cell_ctr),
                Paragraph(flag_str, cell_ctr),
                Paragraph(f"{xml_escape(r['orig_currency'])} {r['orig_amount']:,.2f}", cell_right),
                Paragraph(rate_str, cell_right),
                Paragraph(f"{sign}{r['mc_amount']:,.2f}", amt_style),
                Paragraph(xml_escape(r['reference'] or '-'), cell_style),
            ])

        table_data.append([
            Paragraph(f"<b>{_('TOTAL')}</b>", cell_ctr),
            Paragraph(f"<b>{dataset['count']} txs</b>", cell_style),
            Paragraph('', cell_style),
            Paragraph(f"<b>{_('In')}: +{dataset['total_income']:,.2f} &nbsp;|&nbsp; {_('Out')}: -{dataset['total_expense']:,.2f}</b>", cell_style),
            Paragraph('', cell_ctr),
            Paragraph('', cell_ctr),
            Paragraph('', cell_right),
            Paragraph('', cell_right),
            Paragraph(f"<b>{dataset['net_flow']:+,.2f}</b>", cell_bold_g if dataset['net_flow'] >= 0 else cell_bold_r),
            Paragraph('', cell_style),
        ])

        t = Table(table_data, colWidths=col_widths, repeatRows=1)
        t.setStyle(TableStyle([
            ('BACKGROUND', (0, 0), (-1, 0), colors.HexColor('#1E3A5F')),
            ('ROWBACKGROUNDS', (0, 1), (-1, -2), [colors.white, colors.HexColor('#F8FAFC')]),
            ('BACKGROUND', (0, -1), (-1, -1), colors.HexColor('#E2E8F0')),
            ('GRID', (0, 0), (-1, -1), 0.35, colors.HexColor('#CBD5E1')),
            ('LINEABOVE', (0, -1), (-1, -1), 1.2, colors.HexColor('#1E3A5F')),
            ('VALIGN', (0, 0), (-1, -1), 'MIDDLE'),
            ('LEFTPADDING', (0, 0), (-1, -1), 3),
            ('RIGHTPADDING', (0, 0), (-1, -1), 3),
            ('TOPPADDING', (0, 0), (-1, -1), 3),
            ('BOTTOMPADDING', (0, 0), (-1, -1), 3),
        ]))
        elements.append(t)

    def _draw_footer(canvas, doc_obj):
        canvas.saveState()
        canvas.setFont('Helvetica', 7.5)
        canvas.setFillColor(colors.HexColor('#64748B'))
        canvas.drawString(1.0 * cm, 0.7 * cm, _("CashFlow — Detailed Transactions Report (%(d1)s to %(d2)s)") % {'d1': dataset['date_from_str'], 'd2': dataset['date_until_str']})
        canvas.drawRightString(page_size[0] - 1.0 * cm, 0.7 * cm, _("Page %(p)s") % {'p': doc_obj.page})
        canvas.restoreState()

    doc.build(elements, onFirstPage=_draw_footer, onLaterPages=_draw_footer)

    filename = f"transactions_{dataset['date_from_str']}_to_{dataset['date_until_str']}.pdf"
    response = HttpResponse(buf.getvalue(), content_type='application/pdf')
    response['Content-Disposition'] = f'attachment; filename="{filename}"'
    return response
