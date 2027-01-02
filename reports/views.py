from django.contrib.auth.decorators import login_required
from django.http import HttpResponseForbidden
from django.shortcuts import get_object_or_404
from django.utils.translation import gettext as _

from reports.pdf import *
from reports.detailed_export import (
    build_detailed_transactions_dataset,
    generate_detailed_transactions_pdf,
    generate_detailed_transactions_xlsx,
)
from core.models import Account

# Create your views here.

@login_required
def monthly_transactions_report(request, account):
    '''
    Summary:
        This function generates a PDF report of the monthly transactions.

    Parameters:
        request: The HTTP request object.
        account: The ID of the account for which the report is generated.

    Returns:
        HttpResponse: A PDF response containing the monthly transactions report.
    '''

    year = request.GET.get('year')
    month = request.GET.get('month')
    account = get_object_or_404(Account, id=account, owner=request.user)

    return generate_monthly_transactions_report(request, account, year, month)

@login_required
def monthly_report_general(request):
    '''
    Summary:
        This function generates a PDF report of the monthly transactions for all accounts.

    Parameters:
        request: The HTTP request object.

    Returns:
        HttpResponse: A PDF response containing the monthly transactions report for all accounts.
    '''

    year = request.GET.get('year')
    month = request.GET.get('month')
    
    if not request.user.is_authenticated:
        return HttpResponseForbidden()

    return generate_monthly_transactions_report_all_accounts(request, year, month)

@login_required
def yearly_report_general(request):
    '''
    Summary:
        This function generates a PDF report of the yearly transactions for all accounts.

    Parameters:
        request: The HTTP request object.

    Returns:
        HttpResponse: A PDF response containing the yearly transactions report for all accounts.
    '''

    year = request.GET.get('year')
    
    if not request.user.is_authenticated:
        return HttpResponseForbidden()

    return generate_yearly_transactions_report_all_accounts(request, year)

@login_required
def yearly_transactions_report(request, account):
    '''
    Summary:
        This function generates a PDF report of the yearly transactions.

    Parameters:
        request: The HTTP request object.
        account: The ID of the account for which the report is generated.

    Returns:
        HttpResponse: A PDF response containing the yearly transactions report.
    '''

    year = request.GET.get('year')
    account = get_object_or_404(Account, id=account, owner=request.user)

    return generate_yearly_transactions_report(request, account, year)

@login_required
def tag_report(request):
    '''
    Summary:
        This function generates a PDF report of the tag distribution.

    Parameters:
        request: The HTTP request object.

    Returns:
        HttpResponse: A PDF response containing the tag distribution report.
    '''
    
    if not request.user.is_authenticated:
        return HttpResponseForbidden()

    return generate_current_tags_report(request)

@login_required
def current_balances_accounts(request):
    '''
    Summary:
        This function generates a PDF report of the current balances of all accounts.

    Parameters:
        request: The HTTP request object.

    Returns:
        HttpResponse: A PDF response containing the current balances report.
    '''

    if not request.user.is_authenticated:
        return HttpResponseForbidden()

    return current_balances_report_accounts(request)


@login_required
def detailed_transactions_export(request):
    """
    Exports ALL individual transactions matching the requested period & filters
    as either a landscape PDF (?format=pdf) or multi-sheet Excel workbook (?format=xlsx).
    """
    if not getattr(request.user, 'main_currency', None):
        return HttpResponseForbidden(_("Please configure a main currency first."))

    fmt = (request.GET.get('format') or 'pdf').lower()
    dataset = build_detailed_transactions_dataset(request)
    if fmt == 'xlsx':
        return generate_detailed_transactions_xlsx(dataset)
    return generate_detailed_transactions_pdf(dataset)