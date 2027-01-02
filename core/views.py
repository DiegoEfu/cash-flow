"""
This file contains views for the core application.
Views are functions that handle HTTP requests and return HTTP responses.
They are the core of the Django framework.

The views here are for the main application, the ones that will be used by normal users.
Most of them are generic views that use Django's generic view system.
"""

from typing import Any
from django.utils.translation import gettext as _, gettext_lazy as _l
from django.db.models.query import QuerySet
from django.db.models import Sum, F, Prefetch, Case, When, Q, Value
from django.db.models.functions import Coalesce
from django.db.models import DecimalField
from django.db import transaction
from django.conf import settings
from django.http import HttpRequest, HttpResponse, HttpResponseForbidden, HttpResponseBadRequest, JsonResponse, FileResponse, Http404
from django.shortcuts import render, redirect, get_object_or_404
from django.urls import reverse

from django.contrib.auth import logout, update_session_auth_hash
from django.contrib.auth.decorators import login_required
from django.contrib.auth.mixins import LoginRequiredMixin, UserPassesTestMixin
from django.contrib.auth.views import LoginView
from django.views.generic import FormView, ListView
from django.contrib import messages
from django.views.generic import View
from django.forms.models import model_to_dict

from .utils import get_current_exchange_rates, get_exchange_rates_as_of, update_tag_history, find_transaction_fitting_exchange_rate, convert_all, convert_each, convert_all_transactions_amounts_to_main_currency_precisely, calculate_percentage, get_new_exchange_rate, scrape_bcv_rates

from decimal import Decimal
import calendar
import datetime
import os


class SuperuserRequiredMixin(LoginRequiredMixin, UserPassesTestMixin):
    """Restricts access strictly to authenticated superusers (HTTP 403 otherwise)."""
    def test_func(self):
        return bool(self.request.user and self.request.user.is_superuser)

from .forms import *
from .models import *
from .filters import *
from .constants import *

# Create your views here.

from django.views import View

class WelcomeView(View):
    """
    Summary:
    This class is a Django View that handles the welcome page for
    authenticated users. It will show a summary of the user's current
    balance, their income and expenses for the current month, and
    their exchange rates.

    Attributes:
    template_name (str): The template to render for the welcome page.

    Methods:
    get_context_data(request)
    get(request)

    """
    template_name = 'welcome.html'

    def get_context_data(self, request):
        """
        Summary:
        This method is used to generate the context data for the welcome page.
        It will gather the user's accounts, their exchange rates, and the total
        amount of money they have in each currency.

        Parameters:
        request - The request object passed to the view.

        Returns:
        context - A dictionary with the user's accounts, exchange rates, and
        total balance in each currency.
        """
        if request.user.is_authenticated:
            exchange_rates = get_current_exchange_rates()
            today = datetime.date.today()

            amounts_balance = Account.objects.filter(
                owner=request.user, visible=True
            ).values('currency').annotate(total=Sum('current_balance'))

            main_currency_pk = request.user.main_currency.currency.pk

            amounts = list(Transaction.objects.select_related('from_account__currency').filter(
                Q(from_account__owner=request.user) | Q(user=request.user),
                hold=False, internal=False, date__month=today.month, date__year=today.year
            ).exclude(from_account__visible=False).values(
                'exchange_rate', 'amount', 'transaction_type', 'opening', 'date',
                from_account__currency=Case(
                    When(from_account__currency__isnull=False, then=F('from_account__currency')),
                    When(from_account__currency__isnull=True, then=Value(main_currency_pk)),
                )
            ))
            amounts_income = [t for t in amounts if t['transaction_type'] == '+' and not t['opening']]
            amounts_expense = [t for t in amounts if t['transaction_type'] == '-' and not t['opening']]

            total_balance = convert_all(amounts_balance, main_currency_pk, exchange_rates)
            total_income = convert_all_transactions_amounts_to_main_currency_precisely(amounts_income, main_currency_pk)
            total_expense = convert_all_transactions_amounts_to_main_currency_precisely(amounts_expense, main_currency_pk)

            previous_month = today.month - 1 if today.month > 1 else 12
            year = today.year if previous_month != 12 else today.year - 1
            prev_month_end = datetime.date(year, previous_month, calendar.monthrange(year, previous_month)[1])
            prev_exchange_rates = get_exchange_rates_as_of(prev_month_end)

            balances_last_month = HistoricBalance.objects.filter(
                account__owner=request.user, account__visible=True, month=previous_month, year=year
            )
            if balances_last_month.exists():
                balances_last_month = balances_last_month.values(currency=F('account__currency')).annotate(total=Sum('balance'))
                balance_last_month = convert_all(balances_last_month, main_currency_pk, prev_exchange_rates)
            else:
                balance_last_month = Decimal('0.00')

            transactions = list(Transaction.objects.select_related('from_account__currency').filter(
                Q(from_account__owner=request.user) | Q(user=request.user),
                hold=False, date__year=year, date__month=previous_month, internal=False
            ).exclude(from_account__visible=False).values(
                'exchange_rate', 'amount', 'transaction_type', 'opening', 'date',
                from_account__currency=Case(
                    When(from_account__currency__isnull=False, then=F('from_account__currency')),
                    When(from_account__currency__isnull=True, then=Value(main_currency_pk)),
                )
            ))

            incomes_last_month = [t for t in transactions if t['transaction_type'] == '+' and not t['opening']]
            income_last_month = convert_all_transactions_amounts_to_main_currency_precisely(incomes_last_month, main_currency_pk)

            expenses_last_month = [t for t in transactions if t['transaction_type'] == '-' and not t['opening']]
            expense_last_month = convert_all_transactions_amounts_to_main_currency_precisely(expenses_last_month, main_currency_pk)

            percentage_balance = calculate_percentage(total_balance, balance_last_month)
            percentage_income = calculate_percentage(total_income, income_last_month)
            percentage_expense = calculate_percentage(total_expense, expense_last_month)

            visible_accounts_count = Account.objects.filter(owner=request.user, visible=True).count()
            current_historic_balances_count = HistoricBalance.objects.filter(
                account__owner=request.user, 
                account__visible=True,
                month=previous_month, 
                year=year
            ).count()

            if visible_accounts_count != current_historic_balances_count:
                with transaction.atomic():
                    existing_account_ids = HistoricBalance.objects.filter(
                        account__owner=request.user,
                        account__visible=True,
                        month=datetime.date.today().month,
                        year=datetime.date.today().year
                    ).values_list('account_id', flat=True)
                    
                    missing_accounts = Account.objects.filter(
                        owner=request.user, 
                        visible=True
                    ).exclude(id__in=existing_account_ids)
                    
                    for account in missing_accounts:
                        HistoricBalance.objects.create(
                            account=account,
                            balance=account.current_balance,
                            month=datetime.date.today().month,
                            year=datetime.date.today().year
                        )

            with transaction.atomic():
                for tag in request.user.tags.all():
                    update_tag_history(tag.pk)

            cashflow = total_income - total_expense
            cashflow_last_month = income_last_month - expense_last_month
            percentage_cashflow = calculate_percentage(cashflow, cashflow_last_month)

            return {
                    'balance': round(total_balance, 2),
                    'current_month_income': round(total_income, 2),
                    'current_month_expense': round(total_expense, 2),
                    'balance_last_month': round(balance_last_month, 2),
                    'income_last_month': round(income_last_month, 2),
                    'expense_last_month': round(expense_last_month, 2),
                    'cash_flow': round(cashflow, 2),
                    'cash_flow_last_month': round(cashflow_last_month, 2),
                    'percentage_balance': percentage_balance,
                    'percentage_income': percentage_income,
                    'percentage_expense': percentage_expense,
                    'percentage_cash_flow': percentage_cashflow,
            }

    def update_balances(self, request, *args, **kwargs):
        """
        Updates all the balances of the user and returns a json response with them.

        Parameters:
        request (HttpRequest): The request that triggered the view.

        Returns:
        dict: A dictionary with the following keys:
            - balance (float): The total balance of the user.
            - current_month_income (float): The total income of the current month of the user.
            - current_month_expense (float): The total expense of the current month of the user.
            - balance_last_month (float): The total balance of the last month of the user.
            - income_last_month (float): The total income of the last month of the user.
            - expense_last_month (float): The total expense of the last month of the user.
            - cash_flow (float): The cash flow of the user in the current month.
            - cash_flow_last_month (float): The cash flow of the user in the last month.
            - percentage_balance (str): The percentage change of the balance of the user between the last month and the current month.
            - percentage_income (str): The percentage change of the income of the user between the last month and the current month.
            - percentage_expense (str): The percentage change of the expense of the user between the last month and the current month.
            - percentage_cash_flow (str): The percentage change of the cash flow of the user between the last month and the current month.
        """
        current_month = datetime.date.today().month
        current_year = datetime.date.today().year
        visible_accounts = Account.objects.filter(owner=request.user, visible=True)
        historic_balances = HistoricBalance.objects.filter(
            account__owner=request.user, 
            account__visible=True,
            month=current_month, 
            year=current_year
        )

        if historic_balances.count() != visible_accounts.count():
            for account in visible_accounts:
                HistoricBalance.objects.get_or_create(
                    account=account,
                    month=current_month,
                    year=current_year,
                    defaults={'balance': account.current_balance}
                )

    def get(self, request, *args, **kwargs):
        """
        Handles GET requests for the home page.

        Parameters:
        request (HttpRequest): The request that triggered the view.

        Returns:
        HttpResponse: The rendered home page.
        """
        context = self.get_context_data(request)
        
        if(request.user.is_authenticated):
            get_new_exchange_rate()  # Ideally change this to a cron job, but it's a paid feature in PythonAnywhere so I'm leaving it as it is for now
            self.update_balances(request)
            
        return render(request, self.template_name, context=context)

class LoginView(LoginView):
    """
    A custom login view for the application.

    Properties:
    - template_name (str): The name of the template to use for the login page.

    Methods:
    - get_success_url (HttpRequest): Returns the URL to redirect to after a successful login.
    - get (HttpRequest, *args, **kwargs): Handles GET requests for the login page.
    """
    template_name = 'login.html'

    def get_success_url(self) -> str:
        """
        Summary:
        Returns the URL to redirect to after a successful login.

        Returns:
        str: The URL to redirect to after a successful login.
        """

        return '/'
    
    def get(self, request: HttpRequest, *args: str, **kwargs: Any) -> HttpResponse:
        """
        Summary:
        Handles GET requests for the login page.

        Parameters:
        request (HttpRequest): The request that triggered the view.

        Returns:
        HttpResponse: The rendered login page.
        """
        
        if(request.user.is_authenticated):
            return redirect('/')
        
        return super().get(request, *args, **kwargs)
    
    def post(self, request: HttpRequest, *args: str, **kwargs: Any) -> HttpResponse:
        """
        Summary:
        Handles POST requests for the login page.

        Parameters:
        request (HttpRequest): The request that triggered the view.

        Returns:
        HttpResponse: The rendered login page.
        """
        response = super().post(request, *args, **kwargs)

        if(response.status_code == 200 and not request.user.is_authenticated):
            messages.warning(request, _("Provided credentials are invalid."))

        return response
    
class SignUpView(FormView):
    """
    Summary:
    A custom sign up view for the application.

    Properties:
    - template_name (str): The name of the template to use for the sign up page.
    - form_class (Form): The form class to use for the sign up page.
    - success_url (str): The URL to redirect to after a successful sign up.

    Methods:
    - form_valid (Form): Handles valid form submissions and creates a new user.
    - get (HttpRequest, *args, **kwargs): Handles GET requests for the sign up page.
    """
    template_name = 'signup.html'
    form_class = UserForm
    success_url = "/login"

    def form_valid(self, form: Any) -> HttpResponse:
        """
        Summary:
        Handles valid form submissions and creates a new user.

        Parameters:
        form (Form): The form that was submitted.

        Returns:
        HttpResponse: The response to return to the user.
        """
        with transaction.atomic():
            res = super().form_valid(form)

            form.instance.is_active = True
            form.instance.is_staff = False
            form.instance.is_superuser = False
            form.instance.username = form.instance.email
            form.save()

            MainCurrency.objects.create(user=form.instance, currency=Currency.objects.get(pk=self.request.POST['main_currency']))

            messages.success(self.request, _("Your account has been created successfully. Now log in."))

        return res
    
    def form_invalid(self, form: Any) -> HttpResponse:
        """
        Summary:
        Handles invalid form submissions and returns the appropriate response.

        Parameters:
        form (Form): The form that was submitted and found to be invalid.

        Returns:
        HttpResponse: The response to return to the user, indicating the form was invalid.
        """

        messages.error(self.request, _("An error has ocurred while creating your user."))
        return super().form_invalid(form)

class GeneralListView(LoginRequiredMixin, ListView):
    """
    Summary:
    A base class for ListViews that should be used when the items being listed are related to the user.

    Properties:
    model (Model): The model that should be used to retrieve the list of items.
    template_name (str): The name of the template that should be used to render the ListView.
    paginate_by (int): The number of items to show per page.

    Methods:
    get_context_data(self, **kwargs: Any): Retrieves the context data that should be used to render the ListView, including the list of items and pagination information.
    """
    model = None  # This attribute must be overridden in the subclass
    template_name = '' # must be overridden by a partial
    paginate_by = 5 # pagination used by default

    def get_context_data(self, **kwargs: Any):
        """
        Summary:
        Retrieves the context data that should be used to render the ListView, including the filter class.

        Parameters:
        kwargs (Any): Additional context data that might be needed.

        Returns:
        dict: A dictionary containing the context data for rendering the ListView.
        """

        context = super().get_context_data(**kwargs)
        context['filter'] = self.filter_class()
        return context

    def paginate_queryset(self, queryset, page_size):
        """
        Summary:
        Paginates the queryset with the given page size.

        Parameters:
        queryset (QuerySet): The queryset that should be paginated.
        page_size (int): The number of items to show per page.

        Returns:
        tuple: A tuple containing the paginated queryset and the pagination information.
        """
        return super().paginate_queryset(queryset.qs, page_size)

## ACCOUNT VIEWS
class AccountListView(GeneralListView):
    """
    Summary:
    This view is responsible for listing the user's accounts. It uses the `Account` model to retrieve
    and display all visible accounts belonging to the authenticated user. The view also supports filtering
    and pagination of the account list.

    Properties:
    - model (Model): The Django model `Account` used to retrieve and display account data.
    - template_name (str): The template used to render the list of accounts.
    - filter_class (Type[FilterSet]): The filter class used to filter the accounts based on user input.

    Methods:
    - get_queryset(self) -> QuerySet[Any]: Retrieves the filtered queryset of accounts visible to the user.
    - get_current_month(self): Returns the current month as an integer.
    - get_current_year(self): Returns the current year as an integer.
    - get_previous_month(self): Returns the previous month as an integer.
    - get_previous_year(self): Returns the previous year as an integer.
    - aggregate_currency(self, account, transaction_type, current_year, current_month): Aggregates the total transaction amounts for a specific month and year.
    """

    model = Account
    template_name = 'partials/accounts/accounts.html'
    filter_class = AccountFilter

    def get_queryset(self) -> QuerySet[Any]:
        """
        Summary:
        Retrieves the filtered queryset of accounts that are visible to the authenticated user.

        Parameters:
        None

        Returns:
        QuerySet[Any]: A queryset containing the accounts that match the search parameters and are visible to the user.
        """

        queryset = self.model.objects.filter(owner=self.request.user, visible=True).prefetch_related(
            'accounts_money_tags', 'transaction_from_account'
        ).select_related('currency')

        search_params = self.request.GET or self.request.session.get('previous_search')
        self.request.session['previous_search'] = search_params
        return self.filter_class(search_params, queryset=queryset)
    
    def get_current_month(self):
        """
        Summary:
        Returns the current month as an integer.

        Returns:
        int: The current month as an integer.
        """
        return datetime.date.today().month
    
    def get_current_year(self):
        """
        Summary:
        Returns the current year as an integer.

        Returns:
        int: The current year as an integer.
        """
        return datetime.date.today().year
    
    def get_previous_month(self):
        """
        Summary:
        Returns the previous month as an integer. If the current month is January, it returns 12 (December of the previous year).

        Returns:
        int: The previous month as an integer.
        """
        current_month = datetime.date.today().month
        return current_month - 1 if current_month > 1 else 12
    
    def get_previous_year(self):
        
        """
        Summary:
        Returns the previous year as an integer. If the current month is January, it returns the previous year.

        Returns:
        int: The previous year as an integer.
        """
        current_month = self.get_current_month()
        current_year = self.get_current_year()
        return current_year if current_month != 1 else current_year - 1
    
    def aggregate_currency(self, account, transaction_type, current_year=None, current_month=None):
        """
        Summary:
        Aggregates the total external, effective (non-hold, non-internal, non-opening)
        transaction amounts for a specific month and year.
        """
        today = datetime.date.today()
        current_year = current_year or today.year
        current_month = current_month or today.month
        return account.transaction_from_account.filter(
            date__year=current_year, date__month=current_month,
            transaction_type=transaction_type,
            hold=False, internal=False, opening=False
        ).aggregate(total=Sum('amount'))['total'] or Decimal('0.00')

    def aggregate_main_currency(self, account, transaction_type, current_year=None, current_month=None):
        """
        Aggregates monthly external effective transactions for an account converted using
        each transaction's historical exchange rate.
        """
        today = datetime.date.today()
        current_year = current_year or today.year
        current_month = current_month or today.month
        txs = account.transaction_from_account.filter(
            date__year=current_year, date__month=current_month,
            transaction_type=transaction_type,
            hold=False, internal=False, opening=False
        ).values('amount', 'from_account__currency', 'date', 'exchange_rate')
        return convert_all_transactions_amounts_to_main_currency_precisely(
            txs, self.request.user.main_currency.currency.pk
        )
    
    def get_object_list(self, object_list, exchange_rates):
        """
        Aggregates the total income, expenses, assigned and start balance for all accounts in the given object_list.
        Current balances use active exchange rates; monthly flows use each transaction's historical rate;
        previous month start balances use exchange rates as of the end of the previous month.
        """
        result = []
        main_currency_pk = self.request.user.main_currency.currency.pk
        previous_month = self.get_previous_month()
        year = self.get_previous_year()
        prev_month_end = datetime.date(year, previous_month, calendar.monthrange(year, previous_month)[1])
        prev_exchange_rates = get_exchange_rates_as_of(prev_month_end)

        for account in object_list:
            monthly_income_total = self.aggregate_currency(account, '+')
            monthly_expense_total = self.aggregate_currency(account, '-')
            assigned_total = account.accounts_money_tags.aggregate(total=Sum('amount'))['total'] or Decimal('0.00')
            current_balance_total = account.current_balance
         
            monthly_income = self.aggregate_main_currency(account, '+')
            monthly_expense = self.aggregate_main_currency(account, '-')
            assigned = convert_all(
                [{'total': assigned_total, 'currency': account.currency.pk}],
                main_currency_pk, exchange_rates
            )
            mc_bal = convert_all(
                [{'total': current_balance_total, 'currency': account.currency.pk}],
                main_currency_pk, exchange_rates
            )
            not_assigned = {
                'account_currency': current_balance_total - assigned_total,
                'main_currency': mc_bal - assigned
            }
            
            try:
                start_balance_ac = account.account_historic_balance.get(year=year, month=previous_month).balance
            except Exception:
                start_balance_ac = account.transaction_from_account.filter(opening=True).first().amount if account.transaction_from_account.filter(opening=True).exists() else Decimal('0.00')
            
            start_balance_mc = convert_all(
                [{'total': start_balance_ac, 'currency': account.currency.pk}],
                main_currency_pk, prev_exchange_rates
            )

            result.append({
                'account': account,
                'monthly_income': {'account_currency': monthly_income_total, 'main_currency': monthly_income},
                'monthly_expenses': {'account_currency': monthly_expense_total, 'main_currency': monthly_expense},
                'assigned': {'account_currency': assigned_total, 'main_currency': assigned},
                'start_balance': {'account_currency': start_balance_ac, 'main_currency': start_balance_mc},
                'not_assigned': not_assigned,
                'mc_bal': mc_bal
            })

        return result
    
    def get_context_data(self, **kwargs: Any):
        """
        Retrieves the context data that should be used to render the ListView, including the exchange rates, aggregated data for each account, and the filter class.

        Parameters:
        kwargs (Any): Additional context data that might be needed.

        Returns:
        dict: A dictionary containing the context data for rendering the ListView.
        """
        context = super().get_context_data(**kwargs)
        exchange_rates = get_current_exchange_rates()

        object_list = self.get_object_list(context['object_list'], exchange_rates)
        
        context['object_list'] = object_list

        previous_search = self.request.session.get('previous_search')
        if previous_search:
            context['filter'] = self.filter_class(previous_search)

        years = []
        for year in range(self.request.user.date_joined.year, datetime.date.today().year + 1):
            years.append(year)
        context['years'] = years
        
        if(self.request.GET != {}):
            self.request.session['previous_search'] = self.request.GET
        
        return context
    
    def post(self, request):
        """
        Handles the POST request sent when the user wants to delete an account.

        The view will retrieve the account with the given primary key, set its visible flag to False, and save the changes.

        If the account does not exist, the view will redirect to the accounts page with an error message.

        If the account was successfully deleted, the view will redirect to the accounts page with a success message.

        Parameters:
        request (HttpRequest): The request object sent by the client.

        Returns:
        HttpResponse: A redirect to the accounts page with a message about the outcome of the deletion.
        """
        if(request.POST.get('pk')):
            try:
                with transaction.atomic():
                    account = Account.objects.get(pk=request.POST['pk'], owner=request.user)
                    account.visible = False
                    account.save()

            except Account.DoesNotExist:
                messages.error(request, _("The account you are trying to delete does not exist."))
                return redirect("/accounts")

            messages.warning(request, _("The account has been deleted successfully."))
            return redirect("/accounts")

class AccountSumaryTableView(AccountListView):
    """
    Summary:
    This class is a Django View that handles the summary table for all accounts, including the balance, income and expenses for the current month, and the exchange rates.

    Properties:
    model (Model): The model that should be used to retrieve the list of items.
    template_name (str): The name of the template that should be used to render the ListView.
    paginate_by (int): The number of items to show per page.

    Methods:
    get_context_data(self, **kwargs: Any): Retrieves the context data that should be used to render the ListView, including the list of items and pagination information.
    """
    template_name = 'partials/accounts/summary.html'
    paginate_by = None

    def get_context_data(self, **kwargs: Any):
        """
        Retrieves the context data that should be used to render the ListView, including the exchange rates, aggregated data for each account, and the filter class.

        Parameters:
        kwargs (Any): Additional context data that might be needed.

        Returns:
        dict: A dictionary containing the context data for rendering the ListView.
        """
        qs = self.get_queryset().qs
        context = {}
        exchange_rates = get_current_exchange_rates()
        
        object_list = self.get_object_list(qs, exchange_rates)

        total_income = sum([item['monthly_income']['main_currency'] for item in object_list])
        total_expense = sum([item['monthly_expenses']['main_currency'] for item in object_list])
        total_balance = sum([item['mc_bal'] for item in object_list])
        total_assigned = sum([item['assigned']['main_currency'] for item in object_list])
        total_not_assigned = sum([item['not_assigned']['main_currency'] for item in object_list])

        context['total_in'] = total_income
        context['total_out'] = total_expense
        context['total_balance'] = total_balance
        context['total_assigned'] = total_assigned
        context['total_not_assigned'] = total_not_assigned

        return context

class AccountCreation(LoginRequiredMixin, FormView):
    """
    Summary:
    This class is a Django View that handles the creation of new accounts. It uses a form to gather data about the account
    and saves it to the database. If the account has a positive balance, an initial transaction is created to represent
    the opening balance. Additionally, a historic balance record is created for the account.

    Properties:
    form_class (Form): The form class used to create a new account.
    template_name (str): The name of the template used to render the form.
    success_url (str): The URL to redirect to upon successful form submission.

    Methods:
    form_valid(form: Any): Handles the successful submission of the form. Saves the account and creates initial transactions and historic balance records if needed.
    form_invalid(form: Any) -> HttpResponse: Handles the case where the form is invalid by re-rendering the form with errors.
    """

    form_class = AccountForm
    template_name = 'partials/accounts/form.html'
    success_url = "/accounts"

    def form_valid(self, form: Any):
        """
        Summary:
        Handles the successful submission of the account creation form.

        This method saves the account and, if the account has a positive balance,
        creates an initial transaction to represent the opening balance. Additionally,
        it creates a historic balance record for the account.

        Parameters:
        form (Any): The form containing the account data.

        Returns:
        HttpResponse: The response to be sent after the form is successfully processed.
        """
        res = super().form_valid(form)

        with transaction.atomic():
            form.instance.owner = self.request.user
            form.save()

            now = datetime.datetime.now()
            opening_date = form.instance.opening_time or now

            if form.instance.current_balance > 0:
                exchange_rate = None
                try:
                    exchange_rate = find_transaction_fitting_exchange_rate(
                        form.instance.currency,
                        self.request.user.main_currency.currency,
                        opening_date
                    )
                except Exception:
                    exchange_rate = None

                Transaction.objects.create(
                    from_account=form.instance,
                    amount=form.instance.current_balance,
                    transaction_type='+',
                    description=OPENING_BALANCE_DESCRIPTION,
                    date=opening_date,
                    opening=True,
                    internal=True,
                    exchange_rate=exchange_rate
                )

            # Create the first historic balance based on the initial balance
            hb_year = opening_date.year
            hb_month = opening_date.month
            historic_balance, created = HistoricBalance.objects.get_or_create(
                account=form.instance,
                year=hb_year,
                month=hb_month,
                defaults={'balance': form.instance.current_balance}
            )
            if not created:
                historic_balance.balance = form.instance.current_balance
                historic_balance.save()

            # Initialize MoneyTags for all existing tags
            for tag in Tag.objects.filter(user=self.request.user):
                MoneyTag.objects.get_or_create(tag=tag, account=form.instance, defaults={'amount': Decimal('0.00')})

        messages.success(self.request, _("The account has been created successfully."))
        return res
    
    def form_invalid(self, form: Any) -> HttpResponse:
        """
        Summary:
        Handles the case where the form is invalid by re-rendering the form with errors.

        This method is called when the form is invalid and it renders the form with errors in the template.

        Parameters:
        form (Any): The form containing the account data.

        Returns:
        HttpResponse: The response to be sent after the form is successfully processed.
        """
        
        return render(self.request, 'partials/accounts/form.html', {'form': form})
    
class AccountUpdate(AccountCreation):
    """
    Summary:
    This class is a Django View that handles the update of existing accounts. It uses a form to gather data about the account
    and saves it to the database. If the account has a positive balance, an initial transaction is created to represent
    the opening balance. Additionally, a historic balance record is created for the account.

    Properties:
    form_class (Form): The form class used to update an existing account.
    template_name (str): The name of the template used to render the form.
    success_url (str): The URL to redirect to upon successful form submission.

    Methods:
    form_valid(form: Any): Handles the successful submission of the form. Saves the account and creates initial transactions and historic balance records if needed.
    form_invalid(form: Any) -> HttpResponse: Handles the case where the form is invalid by re-rendering the form with errors.
    get_context_data(self, **kwargs: Any) -> dict[str, Any]: Retrieves the context data that should be used to render the template, including the form and a flag to indicate if this is an update or a creation.
    """
    def form_valid(self, form: Any):
        """
        Summary:
        Handles the successful submission of the account update form.

        This method saves the updated account data. It uses a transaction to ensure
        that the update is atomic. Upon successful update, it displays a success message
        to the user.

        Parameters:
        form (Any): The form containing the updated account data.

        Returns:
        HttpResponse: A redirect response to the accounts page after the form is successfully processed.
        """

        with transaction.atomic():
            instance = get_object_or_404(Account, pk=self.kwargs['pk'], owner=self.request.user)
            form = self.form_class(form.data, instance=instance)
            form.save()

            messages.success(self.request, _("The Account has been updated successfully."))

        return redirect("/accounts")
    
    def form_invalid(self, form: Any) -> HttpResponse:
        """
        Summary:
        Handles the case where the account update form is invalid by re-rendering the form with errors.

        This method is called when the form submission fails validation. It renders the form template
        with error messages, allowing the user to correct the input.

        Parameters:
        form (Any): The form containing the data that was submitted and found to be invalid.

        Returns:
        HttpResponse: The response to render the form with errors.
        """

        return render(self.request, 'partials/accounts/form.html', {'form': form, 'edit': True})
    
    def get_context_data(self, **kwargs: Any) -> dict[str, Any]:
        """
        Summary:
        Returns a dictionary of context variables for the account update template.

        This method overrides the default get_context_data method to include the
        account instance being updated and a flag indicating that the form is for
        editing.

        Parameters:
        **kwargs (Any): Any additional keyword arguments.

        Returns:
        dict[str, Any]: A dictionary of context variables.
        """
        instance = get_object_or_404(Account, pk=self.kwargs['pk'], owner=self.request.user)
        return {**super().get_context_data(**kwargs), 'form': self.form_class(instance=instance), 'edit': True}

# TRANSACTIONS VIEWS
class TransactionListView(GeneralListView):
    """
    Summary:
    This class is a Django View that handles the display of all the transactions of an account. It uses a form to filter the transactions
    by date, tags, and more. The transactions are displayed in a table with columns for the date, description, amount, and tags. The view also
    calculates the total balance of the account by summing the amounts of all the transactions.

    Properties:
    model (Model): The model used to retrieve the transactions.
    template_name (str): The name of the template used to render the transactions table.
    filter_class (Filter): The filter class used to filter the transactions.
    paginate_by (int): The number of items to display per page.

    Methods:
    update_tags(account: Account): Updates the tags of the account by creating a MoneyTag for each tag.
    get_queryset(self) -> QuerySet[Any]: Retrieves the filtered and annotated transactions.
    get_context_data(self, **kwargs: Any) -> dict[str, Any]: Retrieves the context data that should be used to render the template, including the form, the transactions, the account, and the total balance.
    """
    
    model = Transaction
    template_name = 'partials/transactions/transactions.html'
    filter_class = TransactionFilter
    paginate_by = 10

    def update_tags(self, account):
        """
        Updates the tags associated with a given account.

        This method retrieves all tags belonging to the current user and ensures that
        a MoneyTag is created for each tag-account combination using an atomic transaction.

        Parameters:
        account (Account): The account for which tags need to be updated.
        """

        with transaction.atomic():
            tags = Tag.objects.filter(user=self.request.user)

            for tag in tags:
                MoneyTag.objects \
                    .get_or_create(
                        tag=tag, account=account
                    )[0]
    
    def get_queryset(self) -> QuerySet[Any]:
        """
        Summary:
        Retrieves the filtered and annotated transactions.

        This method uses the filter class to filter the transactions by the values
        provided in the request GET parameters. The transactions are annotated with
        the previous value of the transaction in the currency of the account.

        Returns:
        QuerySet[Any]: The filtered and annotated transactions.
        """
        account = get_object_or_404(Account, pk=self.kwargs['pk'], owner=self.request.user)
        return self.filter_class(
            self.request.GET,
            queryset=self.model.objects.select_related(
                'exchange_rate', 'tag'
            ).filter(
                from_account=account,
            ).annotate(
                previous_value=F('amount') / F('exchange_rate__exchange_rate'),
            )
        )
    
    def get_context_data(self, **kwargs: Any) -> dict[str, Any]:
        """
        Summary:
        Retrieves the context data necessary for rendering the transaction list view.

        This method extends the default context data by adding account-specific information
        such as the account details, main currency balance, previous balance, assigned and
        not-assigned funds, and transaction details converted to the main currency. It also
        calculates the previous month's balance and updates account tags.

        Parameters:
        **kwargs (Any): Additional keyword arguments.

        Returns:
        dict[str, Any]: A dictionary containing the context data for rendering the transaction list view.
        """

        context = super().get_context_data(**kwargs)
        account = get_object_or_404(Account.objects.select_related('currency'), pk=self.kwargs['pk'], owner=self.request.user)
        exchange_rates = get_current_exchange_rates()
        main_pk = self.request.user.main_currency.currency.pk
        
        context['account'] = account
        context['mc_account_balance'] = convert_all([{'total': account.current_balance, 'currency': account.currency.pk}], main_pk, exchange_rates)
        context['object_list'] = [{
                'mc_amount': convert_all_transactions_amounts_to_main_currency_precisely([{
                    'amount': tx.amount,
                    'from_account__currency': tx.from_account.currency.pk if tx.from_account else main_pk,
                    'date': tx.date,
                    'exchange_rate': tx.exchange_rate.pk if tx.exchange_rate else None,
                }], main_pk),
                'fixed_pk': str(tx.pk).replace('-', ''),
                'transaction': tx,
            } for tx in context['object_list']]
        
        previous_month = datetime.datetime.now().month - 1 if datetime.datetime.now().month > 1 else 12
        year = datetime.datetime.now().year if previous_month != 12 else datetime.datetime.now().year - 1
        prev_month_end = datetime.date(year, previous_month, calendar.monthrange(year, previous_month)[1])
        prev_exchange_rates = get_exchange_rates_as_of(prev_month_end)

        previous_balance = HistoricBalance.objects.filter(account=account, month=previous_month, year=year).values('balance').first()
        if previous_balance is None:
            previous_balance = Decimal('0.00')
        else:
            previous_balance = previous_balance['balance']

        context['previous_balance'] = previous_balance
        context['previous_balance_mc'] = convert_all([{'total': previous_balance, 'currency': account.currency.pk}], main_pk, prev_exchange_rates)
        
        assigned_total = account.accounts_money_tags.aggregate(total=Sum('amount'))['total'] or Decimal('0.00')
        context['assigned'] = assigned_total
        context['assigned_mc'] = convert_all([{'total': assigned_total, 'currency': account.currency.pk}], main_pk, exchange_rates)
        
        not_assigned_total = account.current_balance - assigned_total
        context['not_assigned'] = not_assigned_total
        context['not_assigned_mc'] = context['mc_account_balance'] - context['assigned_mc']
        context['years'] = list(range(account.opening_time.year, datetime.datetime.now().year + 1))
        self.update_tags(account)

        return context

class TransactionCreation(LoginRequiredMixin, FormView):
    """
    Summary:
    This view handles the creation of a transaction from a given account.
    
    Properties:
    form_class (TransactionForm): The form class that will be used to validate the transaction data.
    template_name (str): The template to render for this view.
    
    Methods:
    form_valid(form, account=None): Overrides the form_valid method from the FormView to add the from_account field to the transaction and save it.
    """
    
    form_class = TransactionForm
    template_name = 'partials/transactions/form.html'

    def form_valid(self, form: TransactionForm, account = None) -> HttpResponse:
        """
        Summary:
        Handles the successful submission of the transaction form.

        This method processes the transaction by associating it with the specified account.
        It updates the account's current balance, handles money tags if applicable, and updates 
        the historic balance for the account. All operations are performed atomically to ensure
        data integrity.

        Parameters:
        form (TransactionForm): The form containing the transaction data.
        account (Optional[Account]): The account to associate with the transaction. If not provided, 
                                    it is retrieved using the account's primary key from the URL.

        Returns:
        HttpResponse: A redirect response to the transaction's page after the form is successfully processed.
        """
        
        with transaction.atomic():
            account = get_object_or_404(Account, pk=self.kwargs['pk'] if not account else account, owner=self.request.user)

            form.instance.from_account = account
            form.instance.user = self.request.user
            form.instance.exchange_rate = find_transaction_fitting_exchange_rate(account.currency, self.request.user.main_currency.currency, form.instance.date)
            form.save()

            if not form.instance.hold:
                amount = form.instance.amount if form.instance.transaction_type == '+' else -form.instance.amount
                account.current_balance += amount
                account.save()

                if(form.data.get('tag')):
                    tag_obj = get_object_or_404(Tag, pk=form.data['tag'], user=self.request.user)
                    tag, _created = MoneyTag.objects.get_or_create(tag=tag_obj, account=account, defaults={'amount': Decimal('0.00')})

                    if form.data['transaction_type'] == '+':
                        tag.amount = Decimal(str(tag.amount or 0)) + Decimal(amount)
                        tag.save()
                    else:
                        self.update_tags_and_accounts(amount, account, tag)

                    update_tag_history(form.data['tag'], year=form.instance.date.year, month=form.instance.date.month)
                    if form.instance.date.year != datetime.datetime.now().year or form.instance.date.month != datetime.datetime.now().month:
                        update_tag_history(form.data['tag'])

                historic_balance, _created = HistoricBalance.objects.get_or_create(
                    account=account,
                    month=form.instance.date.month,
                    year=form.instance.date.year,
                    defaults={'balance': account.current_balance}
                )
                
                historic_balance.balance = account.current_balance
                historic_balance.save()

            messages.success(self.request, _("The Transaction has been made successfully."))            

        return redirect(f"/transactions/{account.pk}")

    def update_tags_and_accounts(self, amount, account, tag):
        """
        Summary:
        Adjusts the amounts of MoneyTags for a given account and redistributes amounts
        across different accounts as necessary.

        This method iterates over MoneyTags associated with a specified tag and account,
        adjusting their amounts based on the provided amount. If the amount to be adjusted
        is greater than what is available in the current account, it redistributes the
        deficit to other accounts that share the same tag until the required amount is met
        or all available funds are exhausted.

        Parameters:
        amount (Decimal): The amount to adjust in the MoneyTags.
        account (Account): The account from which the tags are being updated.
        tag (MoneyTag): The MoneyTag associated with the account.

        Side Effects:
        - Adjusts the amount in the MoneyTags.
        - May affect current balances of related accounts.
        - Saves changes to the MoneyTag instances in the database.
        """

        money_tags = MoneyTag.objects.filter(tag=tag.tag).filter(
            Q(account=account) | Q(amount__gt=0)
        ).order_by(
            Case(
                When(account=account, then=0),
                default=1
            )
        )

        amount = abs(amount)
        accounts = []
        tags_to_subtract_from = []
        for money_tag in money_tags:
            converted_amount = convert_each([{'total': amount, 'currency': account.currency.pk}], money_tag.account.currency.pk)[0]['total']
            subtracted_amount = min(money_tag.amount, converted_amount)
            money_tag.amount -= subtracted_amount
            money_tag.save()

            if(account.pk != money_tag.account.pk): 
                accounts.append(money_tag.account)
            
            amount -= convert_each([{'total': subtracted_amount, 'currency': money_tag.account.currency.pk}], account.currency.pk)[0]['total']
                            
            if(amount > 0):
                current_tags_total = MoneyTag.objects.filter(account=account).aggregate(total=Sum('amount'))['total'] or 0
                unassigned_money = max(0, money_tag.account.current_balance - current_tags_total)
                amount -= min(amount, unassigned_money)

            if amount and money_tag.account.pk == account.pk: # If money was not enough to be subtracted from the current account
                ref_amount = amount
                for mt in account.accounts_money_tags.all():
                    if ref_amount > 0:
                        subtracted_amount = min(mt.amount, ref_amount)
                        tags_to_subtract_from.append({'tag': mt.tag, 'amount': subtracted_amount})
                        mt.amount -= subtracted_amount
                        mt.save()
                        print(f"Subtracting {subtracted_amount} from tag {mt.tag}")
                        ref_amount -= subtracted_amount
                    else:
                        break
                            
            if(amount <= 0):
                break

        # This bit is for when the money was not enough to be subtracted from the current account, and needs to be compensated into other accounts
        if(len(tags_to_subtract_from) > 0):                        
            for account in accounts:
                availability = account.current_balance
                availability -= MoneyTag.objects.filter(account=account).aggregate(total=Sum('amount'))['total'] or 0

                if(availability > 0):
                    for i,tag in enumerate(tags_to_subtract_from):
                        converted_tag_amount = convert_each([{'total': tag['amount'], 'currency': tag['tag'].money_tags.\
                                                              get_or_create(account=account)[0].account.currency.pk}], account.currency.pk)[0]['total']
                        if converted_tag_amount > 0: # Currency: current account currency
                            exchange_rate = tag['amount'] / converted_tag_amount
                            mt = MoneyTag.objects.get(tag=tag['tag'], account=account)
                            compensation = min(availability, converted_tag_amount)
                            mt.amount += compensation
                            tags_to_subtract_from[i]['amount'] -= compensation * exchange_rate
                            availability -= compensation
                            mt.save()

                            print(f"Adding {compensation} to tag {tag['tag']} on account {account} to compensate for lack of money")

    def form_invalid(self, form: Any) -> HttpResponse:
        """
        Summary:
        If the form is invalid, render the invalid form, adding an error message.

        Parameters:
        form (Any): The invalid form.

        Returns:
        HttpResponse: The rendered template with the invalid form.
        """
        messages.error(self.request, _("An error has ocurred while creating your Transaction."))
        account = get_object_or_404(Account, pk=self.kwargs['pk'], owner=self.request.user)
        return render(self.request, 'partials/transactions/form.html', {'form': form, 'account': account})
    
    def get_form(self, form_class = None):
        """
        Summary:
        Returns an instance of the form to be used in this view.

        Parameters:
        form_class (Any): The form class to be used.

        Returns:
        Form: The instance of the form to be used in this view.
        """
        form = super().get_form(self.form_class)
        form.initial['date'] = datetime.datetime.now()
        form.fields['tag'].queryset = Tag.objects.filter(user=self.request.user)
        return form

    def get_context_data(self, **kwargs: Any) -> dict[str, Any]:
        """
        Summary:
        Retrieves the context data that should be used to render the template, including the account and its tags.

        Parameters:
        kwargs (Any): Additional context data that might be needed.

        Returns:
        dict: A dictionary containing the context data for rendering the TransactionCreation view.
        """
        context = super().get_context_data(**kwargs)
        context['account'] = get_object_or_404(Account.objects.select_related('currency'), pk=self.kwargs['pk'], owner=self.request.user)
        context['tags'] = MoneyTag.objects.filter(account=context['account']).select_related('tag').all()
        return context

class TransactionUpdate(TransactionCreation):
    """
    Summary:
    This class is a Django View that handles the update of existing transactions. It uses a form to gather data about the transaction
    and saves it to the database. If the transaction has a positive balance, an initial transaction is created to represent
    the opening balance. Additionally, a historic balance record is created for the account.

    Properties:
    form_class (Form): The form class used to update an existing transaction.
    template_name (str): The name of the template used to render the form.
    success_url (str): The URL to redirect to upon successful form submission.

    Methods:
    form_valid(form: Any): Handles the successful submission of the form. Saves the transaction and creates initial transactions and historic balance records if needed.
    form_invalid(form: Any): Handles the case where the form is invalid by re-rendering the form with errors.
    get_context_data(self, **kwargs: Any): Retrieves the context data that should be used to render the template, including the form and a flag to indicate if this is an update or a creation.
    get_form(self, form_class = None): Returns an instance of the form to be used in this view.
    """
    
    def form_valid(self, form: Any):
        """
        Summary:
        Handles the successful submission of the transaction form.

        This method processes the transaction by associating it with the specified account.
        It updates the account's current balance, handles money tags if applicable, and updates 
        the historic balance for the account. All operations are performed atomically to ensure
        data integrity.

        Parameters:
        form (TransactionForm): The form containing the transaction data.

        Returns:
        HttpResponse: A redirect response to the transaction's page after the form is successfully processed.
        """
        with transaction.atomic():
            transaction_instance = get_object_or_404(Transaction, pk=self.kwargs['pk'], from_account__owner=self.request.user)
            form = self.form_class(form.data, form.files, instance=transaction_instance)
            account = transaction_instance.from_account
            form.instance.exchange_rate = find_transaction_fitting_exchange_rate(account.currency, self.request.user.main_currency.currency, form.instance.date)

            if not transaction_instance.hold: # If the transaction is not on hold, we need to update the balance
                amount = transaction_instance.amount if transaction_instance.transaction_type == '+' else -transaction_instance.amount
                account.current_balance -= amount
                account.save()

            if not self.request.POST.get('hold'):
                amount = Decimal(form.data['amount'])
                amount = amount if form.data['transaction_type'] == '+' else -amount
                account.current_balance += amount
                account.save()

                if(self.request.POST.get('tag')):
                    if transaction_instance.tag:
                        old_tag = MoneyTag.objects.get(tag=transaction_instance.tag, account=account)
                        old_tag.amount -= transaction_instance.amount if transaction_instance.transaction_type == '+' else -transaction_instance.amount
                        old_tag.amount = max(0, old_tag.amount)
                        old_tag.save()

                    amount = abs(amount)  
                    new_tag_obj = get_object_or_404(Tag, pk=self.request.POST['tag'], user=self.request.user)
                    new_tag, _created = MoneyTag.objects.get_or_create(tag=new_tag_obj, account=account, defaults={'amount': Decimal('0.00')})
                    if(form.data['transaction_type'] == '-'):
                        self.update_tags_and_accounts(amount, account, new_tag)
                    else:                      
                        new_tag.amount += amount
                        new_tag.save()
                
                historic_balance, created = HistoricBalance.objects.get_or_create(
                    account=account,
                    month=form.instance.date.month,
                    year=form.instance.date.year,
                    defaults={'balance': account.current_balance}
                )

                historic_balance.balance = account.current_balance
                historic_balance.save()

            old_tag_pk = transaction_instance.tag.pk if transaction_instance.tag else None
            old_tx_year = transaction_instance.date.year
            old_tx_month = transaction_instance.date.month

            form.save()

            new_tag_pk = form.instance.tag.pk if form.instance.tag else None
            if new_tag_pk:
                update_tag_history(new_tag_pk, year=form.instance.date.year, month=form.instance.date.month)
                if form.instance.date.year != datetime.datetime.now().year or form.instance.date.month != datetime.datetime.now().month:
                    update_tag_history(new_tag_pk)
            if old_tag_pk and (old_tag_pk != new_tag_pk or old_tx_year != form.instance.date.year or old_tx_month != form.instance.date.month):
                update_tag_history(old_tag_pk, year=old_tx_year, month=old_tx_month)
                if old_tx_year != datetime.datetime.now().year or old_tx_month != datetime.datetime.now().month:
                    update_tag_history(old_tag_pk)

            messages.success(self.request, _("The Transaction has been updated successfully."))

        return redirect(f"/transactions/{account.pk}")
    
    def form_invalid(self, form: Any) -> HttpResponse:
        """
        Summary:
        Handles the case where the transaction update form is invalid by re-rendering the form with errors.

        This method is called when the form submission fails validation. It prints the form errors
        to the console and renders the form template with error messages, allowing the user to correct
        the input.

        Parameters:
        form (Any): The form containing the data that was submitted and found to be invalid.

        Returns:
        HttpResponse: The response to render the form with errors.
        """
        instance = get_object_or_404(Transaction, pk=self.kwargs['pk'], from_account__owner=self.request.user)
        return render(self.request, 'partials/transactions/form.html', {'form': form, 'edit': True, 'account': instance.from_account})

    def get_context_data(self, **kwargs: Any) -> dict[str, Any]:
        """
        Summary:
        Retrieves the context data that should be used to render the template, including the account and the form.

        Parameters:
        kwargs (Any): Additional context data that might be needed.

        Returns:
        dict: A dictionary containing the context data for rendering the TransactionUpdate view.
        """
        instance = get_object_or_404(Transaction, pk=self.kwargs['pk'], from_account__owner=self.request.user)
        return {**super().get_context_data(**kwargs), 'account': instance.from_account, 'form': self.form_class(instance=instance), 'edit': True}

class TransactionDelete(LoginRequiredMixin, View):
    """
    Summary:
    This class is a Django View that handles the deletion of existing transactions. It verifies that the user is the owner of the account
    associated with the transaction, and then deletes the transaction, updating the account's current balance and historic balance records
    if the transaction is not on hold.

    Properties:
    model (Model): The model used to retrieve the transactions.

    Methods:
    delete(self, request, *args, **kwargs): Handles the deletion of the transaction. Verifies that the user is the owner of the account
                                             associated with the transaction, and then deletes the transaction, updating the account's
                                             current balance and historic balance records if the transaction is not on hold.
    """
    
    model = Transaction

    def delete(self, request, *args, **kwargs):
        """
        Summary:
        Handles the deletion of the transaction. Verifies that the user is the owner of the account
        associated with the transaction, and then deletes the transaction, updating the account's
        current balance and historic balance records if the transaction is not on hold.

        Parameters:
        request (HttpRequest): The request that triggered this view.
        *args (Any): Additional positional arguments that might be passed to this view.
        **kwargs (Any): Additional keyword arguments that might be passed to this view.

        Returns:
        HttpResponse: A redirect response to the account's page after the transaction is successfully deleted.
        """
        transaction_instance = self.model.objects.get(pk=self.kwargs['pk'])
        account = transaction_instance.from_account

        if(account.owner != request.user):
            return HttpResponseForbidden()
        
        with transaction.atomic():
            del_tag_pk = transaction_instance.tag.pk if transaction_instance.tag else None
            del_tx_year = transaction_instance.date.year
            del_tx_month = transaction_instance.date.month

            if not transaction_instance.hold:
                amount = transaction_instance.amount if transaction_instance.transaction_type == '+' else -transaction_instance.amount
                account.current_balance -= amount
                account.save()

                if transaction_instance.tag:
                    tag = MoneyTag.objects.get(tag=transaction_instance.tag, account=account)
                    tag.amount -= amount
                    tag.save()

                historic_balance, created = HistoricBalance.objects.get_or_create(
                    account=account,
                    month=transaction_instance.date.month,
                    year=transaction_instance.date.year,
                    defaults={'balance': account.current_balance}
                )

                if created:
                    historic_balance.balance = account.current_balance
                else:
                    historic_balance.balance -= amount
                historic_balance.save()
                
            transaction_instance.delete()

            if del_tag_pk:
                update_tag_history(del_tag_pk, year=del_tx_year, month=del_tx_month)
                if del_tx_year != datetime.datetime.now().year or del_tx_month != datetime.datetime.now().month:
                    update_tag_history(del_tag_pk)

        return render(request, 'partials/transactions/updated-balance.html', {'account': account})

@login_required
def transaction_detail(request, pk):
    """
    Summary:
    Renders a detailed modal for a specific transaction, showing all its attributes
    (amounts, converted amount in main currency, tags, accounts, voucher preview),
    along with all related movements (across different accounts for the same user)
    sharing the same reference code.
    """
    transaction_obj = get_object_or_404(
        Transaction.objects.select_related(
            'from_account',
            'from_account__currency',
            'tag',
            'money_tag',
            'exchange_rate',
            'exchange_rate__currency1',
            'exchange_rate__currency2',
            'user'
        ),
        pk=pk
    )

    # Permission check: ensure user owns the account or the transaction
    if transaction_obj.from_account and transaction_obj.from_account.owner != request.user:
        if transaction_obj.user != request.user:
            return HttpResponseForbidden(_("You do not have permission to view this transaction."))
    elif transaction_obj.user and transaction_obj.user != request.user:
        return HttpResponseForbidden(_("You do not have permission to view this transaction."))

    main_currency = request.user.main_currency.currency

    # Calculate converted main currency amount
    if transaction_obj.from_account and transaction_obj.from_account.currency == main_currency:
        mc_amount = transaction_obj.amount
    else:
        tx_dict = {
            'amount': transaction_obj.amount,
            'from_account__currency': transaction_obj.from_account.currency.pk if transaction_obj.from_account else main_currency.pk,
            'date': transaction_obj.date.date() if isinstance(transaction_obj.date, datetime.datetime) else transaction_obj.date,
            'exchange_rate': transaction_obj.exchange_rate.pk if transaction_obj.exchange_rate else None,
        }
        mc_amount = convert_all_transactions_amounts_to_main_currency_precisely([tx_dict], main_currency.pk)

    # Find related movements sharing the same non-empty reference
    related_movements = []
    if transaction_obj.reference and transaction_obj.reference.strip():
        ref_code = transaction_obj.reference.strip()
        matching_txs = Transaction.objects.filter(
            Q(from_account__owner=request.user) | Q(user=request.user),
            reference=ref_code
        ).exclude(pk=transaction_obj.pk).select_related(
            'from_account', 'from_account__currency', 'tag', 'exchange_rate'
        ).order_by('date', 'id')

        for rel in matching_txs:
            if rel.from_account and rel.from_account.currency == main_currency:
                rel_mc = rel.amount
            else:
                rel_dict = {
                    'amount': rel.amount,
                    'from_account__currency': rel.from_account.currency.pk if rel.from_account else main_currency.pk,
                    'date': rel.date.date() if isinstance(rel.date, datetime.datetime) else rel.date,
                    'exchange_rate': rel.exchange_rate.pk if rel.exchange_rate else None,
                }
                rel_mc = convert_all_transactions_amounts_to_main_currency_precisely([rel_dict], main_currency.pk)

            related_movements.append({
                'transaction': rel,
                'mc_amount': round(Decimal(rel_mc), 2),
            })

    context = {
        'transaction': transaction_obj,
        'mc_amount': round(Decimal(mc_amount), 2),
        'related_movements': related_movements,
        'main_currency': main_currency,
    }
    return render(request, 'partials/transactions/detail_modal.html', context)

class GeneralTransactionListView(GeneralListView):
    """
    Summary:
    This class is a Django View that handles the display of all the user's transactions, regardless of the account.

    Properties:
    model (Model): The model used to retrieve the transactions.
    template_name (str): The name of the template used to render the view.
    filter_class (Filter): The filter class used to filter the transactions.
    paginate_by (int): The number of items to display per page.

    Methods:
    get_queryset(self) -> QuerySet[Any]: Retrieves the filtered and annotated transactions.
    get_context_data(self, **kwargs: Any) -> dict[str, Any]: Retrieves the context data that should be used to render the template, including the form, the transactions, the account, and the total balance.
    """
    
    model = Transaction
    template_name = 'partials/transactions/transactions_general.html'
    filter_class = TransactionFilter
    paginate_by = 15
    
    def get_queryset(self) -> QuerySet[Any]:
        """
        Summary:
        Retrieves the filtered and annotated transactions.

        This method uses the filter class to filter the transactions by the values
        provided in the request GET parameters. The transactions are annotated with
        the previous value of the transaction in the currency of the account.

        Returns:
        QuerySet[Any]: The filtered and annotated transactions.
        """
        return self.filter_class(
            self.request.GET,
            queryset=self.model.objects.select_related(
                'from_account', 'from_account__currency', 'tag', 'exchange_rate'
            ).filter(Q(from_account__owner=self.request.user) | Q(user=self.request.user)).exclude(from_account__visible=False)
        ) if len(self.request.GET.keys()) > 1 else self.filter_class({
            'date_from': datetime.datetime.today().replace(day=1, hour=0, minute=0, second=0, microsecond=0),
        })
    
    def get_context_data(self, **kwargs: Any) -> dict[str, Any]:
        """
        Summary:
        Retrieves the context data that should be used to render the template, including the form, the transactions, the account, and the total balance.

        This method extends the default context data by adding information about the user's accounts, such as the total balance of all accounts, the total amount of money coming in and going out, and the total amount of money on hold. The transactions are annotated with the previous value of the transaction in the currency of the account.

        Parameters:
        **kwargs (Any): Additional keyword arguments.

        Returns:
        dict[str, Any]: The context data that should be used to render the template.
        """
        context = super().get_context_data(**kwargs)

        amounts_balance = Account.objects.filter(
            owner=self.request.user, visible=True
        ).values('currency').annotate(total=Sum('current_balance'))
        main_currency = self.request.user.main_currency.currency
        
        if not self.request.GET.get('date_from'):
            context['filter'] = self.filter_class({
                'date_from': datetime.datetime.today().replace(day=1, hour=0, minute=0, second=0, microsecond=0),
            })

        years = []
        for year in range(self.request.user.date_joined.year, datetime.date.today().year + 1):
            years.append(year)
        context['years'] = years

        exchange_rates = get_current_exchange_rates()
        context['object_list'] = [{
            'mc_amount': convert_all_transactions_amounts_to_main_currency_precisely([{
                'amount': tx.amount,
                'from_account__currency': tx.from_account.currency.pk if tx.from_account else main_currency.pk,
                'date': tx.date,
                'exchange_rate': tx.exchange_rate.pk if tx.exchange_rate else None,
            }], main_currency.pk),
            'transaction': tx} for tx in context['object_list']]
        context['current_balance'] = convert_all(amounts_balance, main_currency.pk, exchange_rates)
        
        qs = self.get_queryset().qs
        context['total_in'] = convert_all_transactions_amounts_to_main_currency_precisely([
            {'amount': tx.amount, 'exchange_rate': tx.exchange_rate.pk if tx.exchange_rate else None,
             'from_account__currency': tx.from_account.currency.pk if tx.from_account else main_currency.pk, 'date': tx.date}
            for tx in qs.filter(transaction_type='+', hold=False, internal=False, opening=False)
        ], main_currency.pk)
        context['total_out'] = convert_all_transactions_amounts_to_main_currency_precisely([
            {'amount': tx.amount, 'exchange_rate': tx.exchange_rate.pk if tx.exchange_rate else None,
             'from_account__currency': tx.from_account.currency.pk if tx.from_account else main_currency.pk, 'date': tx.date}
            for tx in qs.filter(transaction_type='-', hold=False, internal=False, opening=False)
        ], main_currency.pk)
        context['total_hold'] = convert_all_transactions_amounts_to_main_currency_precisely([
            {'amount': tx.amount, 'exchange_rate': tx.exchange_rate.pk if tx.exchange_rate else None,
             'from_account__currency': tx.from_account.currency.pk if tx.from_account else main_currency.pk, 'date': tx.date}
            for tx in qs.filter(hold=True, transaction_type='+')
        ], main_currency.pk)
        context['total_cash_flow'] = context['total_in'] - context['total_out']

        context['main_currency']  = main_currency.code
        context['all_accounts'] = Account.objects.filter(owner=self.request.user, visible=True).select_related('currency').order_by('name')
        context['all_tags'] = Tag.objects.filter(user=self.request.user).order_by('name')
        today = datetime.date.today()
        context['default_date_from'] = today.replace(day=1).strftime('%Y-%m-%d')
        context['default_date_until'] = today.strftime('%Y-%m-%d')
        return context

# TAGS VIEWS
class TagCreation(LoginRequiredMixin, FormView):
    """
    Summary:
    This view handles the creation of tags. It uses a form to validate
    and save the tag data submitted by the user. Upon successful creation,
    a success message is displayed to the user.

    Properties:
    form_class (Form): The form class used for tag creation.
    template_name (str): The template used to render the tag creation form.

    Methods:
    form_valid(form: Any) -> HttpResponse: Handles the successful submission
    of the form. Saves the tag to the database and displays a success message.
    """

    form_class = TagForm
    template_name = 'partials/tags/form.html'

    def form_valid(self, form: Any) -> HttpResponse:
        """
        Summary:
        Handles the successful submission of the tag creation form.

        This method saves the tag to the database and displays a success message
        to the user.

        Parameters:
        form (Any): The form containing the tag data.

        Returns:
        HttpResponse: A redirect response to the tags page after the form is successfully processed.
        """
        with transaction.atomic():
            form.instance.user = self.request.user
            form.save()
            for account in Account.objects.filter(owner=self.request.user):
                MoneyTag.objects.get_or_create(tag=form.instance, account=account, defaults={'amount': Decimal('0.00')})

        messages.success(self.request, _("The tag has been created successfully."))

        return redirect("/tags")

class TagListView(GeneralListView):
    """
    Summary:
    This view is responsible for listing all the tags of a user. It uses a filter
    to filter the tags based on the search parameters provided by the user. The
    view also supports pagination of the tag list.

    Properties:
    model (Model): The Django model `Tag` used to retrieve and display tag data.
    template_name (str): The template used to render the tag list.
    filter_class (Type[FilterSet]): The filter class used to filter the tags based
    on user input.
    paginate_by (int): The number of items to display per page.

    Methods:
    get_queryset(self) -> QuerySet[Any]: Retrieves the filtered queryset of tags
    visible to the user.
    """
    model = Tag
    template_name = 'partials/tags/list.html'
    filter_class = TagFilter
    paginate_by = 20

    def get_queryset(self):
        """
        Summary:
        Retrieves the filtered queryset of tags visible to the user.

        This method uses the filter class to filter the tags based on the search
        parameters provided by the user. The tags are annotated with the total
        amount of money assigned to each tag and ordered by the assigned amount
        in descending order.

        Returns:
        QuerySet[Any]: The filtered queryset of tags visible to the user.
        """
        return self.filter_class(
            self.request.GET,
            queryset=self.model.objects.filter(user=self.request.user)
                .prefetch_related(Prefetch('money_tags', 
                                           queryset=MoneyTag.objects
                                                .select_related(
                                                    'account', 
                                                    'account__currency'
                                                )
                                            )
                ).annotate(assigned=Sum('money_tags__amount')).order_by('-assigned')
        )
    
    def get_context_data(self, **kwargs):
        """
        Summary:
        Retrieves the context data necessary for rendering the tag list view.

        This method extends the default context data by adding information about the
        user's accounts, such as the total balance of all accounts, the total amount of
        money assigned to each tag, and the total amount of money not assigned to any
        tag. The tags are annotated with the total amount of money assigned to each tag
        and ordered by the assigned amount in descending order.

        Parameters:
        **kwargs (Any): Additional keyword arguments.

        Returns:
        dict[str, Any]: The context data that should be used to render the template.
        """

        context = super().get_context_data(**kwargs)
        context["accounts"] = self.get_assigned_balance_per_account()
        context["current_balance"] = self.get_current_balance()
        context["assigned_balance"] = self.get_assigned_balance()
        context["not_assigned_balance"] = context["current_balance"] - context["assigned_balance"]
        context["object_list"] = self.get_object_list(context["object_list"])
        return context
    
    def get_assigned_balance_per_account(self):
        """
        Summary:
        Retrieves the assigned balance per account.

        This method retrieves the balance of each account visible to the user, the
        total amount of money assigned to each account from all its tags, and the
        total amount of money not assigned to any tag. The results are returned as a
        list of dictionaries with the following structure:

        - account: The account object.
        - balance: A dictionary containing the total balance of the account in both
          the main currency and the account's currency.
        - assigned: A dictionary containing the total assigned balance of the account
          in both the main currency and the account's currency.
        - not_assigned: A dictionary containing the total unassigned balance of the
          account in both the main currency and the account's currency.

        Returns:
        list: A list of dictionaries containing the assigned balance per account.
        """
        accounts_money_tags = Account.objects.filter(
            owner=self.request.user, visible=True
        ).prefetch_related('accounts_money_tags').select_related('currency').annotate(
            total=Coalesce(Sum('accounts_money_tags__amount'), Decimal(0))
        ).order_by('name')
        exchange_rates = get_current_exchange_rates()
        main_currency_pk = self.request.user.main_currency.currency.pk
        alt = []
        for account in accounts_money_tags:
            assigned, balance = [x['total'] for x in convert_each(
                [{'total': account.total, 'currency': account.currency.pk}, {'total': account.current_balance, 'currency': account.currency.pk}],
                main_currency_pk,
                exchange_rates
            )]

            assigned = assigned if assigned is not None else Decimal('0.00')

            alt.append({'account': account,
            'balance': {
                'main_currency': balance,
                'account_currency': account.current_balance
            },                       
            'assigned': {
                'main_currency': assigned,
                'account_currency': account.total
            }, 'not_assigned': {
                'main_currency': balance - assigned,
                'account_currency': account.current_balance - account.total                
            }})
        
        return alt
    
    def get_current_balance(self):
        """
        Summary:
        Retrieves the total current balance of all accounts visible to the user.

        This method retrieves the balance of each account visible to the user, and
        converts the balance to the user's main currency using the current exchange
        rates.

        Returns:
        Decimal: The total current balance of all accounts visible to the user in the
        user's main currency.
        """
        accounts_balance = Account.objects.filter(
            owner=self.request.user, visible=True
        ).values('currency').annotate(total=Sum('current_balance'))
        return convert_all(accounts_balance, self.request.user.main_currency.currency.pk, get_current_exchange_rates())
    
    def get_assigned_balance(self):
        """
        Summary:
        Retrieves the total assigned balance of all visible accounts owned by the user.

        This method calculates the sum of amounts assigned to accounts via MoneyTags,
        aggregated by currency. The result is then converted to the user's main currency
        using current exchange rates.

        Returns:
        Decimal: The total assigned balance of all visible accounts in the user's main currency.
        """

        assigned_balance = MoneyTag.objects.filter(
            account__owner=self.request.user, account__visible=True
        ).values(currency=F('account__currency__pk')).annotate(total=Sum('amount'))
        return convert_all(assigned_balance, self.request.user.main_currency.currency.pk, get_current_exchange_rates())
    
    def get_object_list(self, object_list):
        """
        Retrieves a list of tags with their total assigned balance and the difference between the current month and the previous month in the user's main currency.
        """
        exchange_rates = get_current_exchange_rates()
        main_currency_pk = self.request.user.main_currency.currency.pk
        alt = []
        for tag in object_list:
            distribution = []
            raw_items = []
            
            for money_tag in tag.money_tags.all():
                if money_tag.amount != 0 and money_tag.account.visible:
                    converted_val = convert_all([{'total': money_tag.amount, 'currency': money_tag.account.currency.pk}], main_currency_pk, exchange_rates)
                    distribution.append({
                        'account': money_tag.account,
                        'amount': money_tag.amount,
                        'converted': converted_val,
                    })
                    raw_items.append({'total': money_tag.amount, 'currency': money_tag.account.currency.pk})

            total = convert_all(raw_items, main_currency_pk, exchange_rates)
            
            alt.append({
                'tag': tag,
                'total': total,
                'distribution': distribution,
                'spent': convert_all_transactions_amounts_to_main_currency_precisely(
                    tag.transactions.filter(
                        date__year=datetime.date.today().year, 
                        date__month=datetime.date.today().month, 
                        transaction_type='-',
                        hold=False,
                        internal=False,
                        opening=False,
                    ).exclude(from_account__visible=False).values(
                        'amount', 'from_account__currency', 'date', 'exchange_rate'
                    ), 
                    main_currency_pk
                ),
                'history': TagHistory.objects.filter(tag=tag).order_by('-year', '-month').values('year', 'month', 'amount', 'spent'),
            })

            previous = TagHistory.objects.filter(
                tag=tag, 
                year=datetime.date.today().year if datetime.date.today().month != 1 else datetime.date.today().year - 1,
                month=datetime.date.today().month - 1 if datetime.date.today().month != 1 else 12
            ).last().amount if TagHistory.objects.filter(
                tag=tag, 
                year=datetime.date.today().year if datetime.date.today().month != 1 else datetime.date.today().year - 1,
                month=datetime.date.today().month - 1 if datetime.date.today().month != 1 else 12
            ) else 0
            alt[-1]['flow'] = total - previous
            alt[-1]['pctg'] = round(alt[-1]['flow'] / previous * 100, 2) if previous != 0 else 0
        return alt

class TagUpdate(LoginRequiredMixin, FormView):
    """
    Summary:
    This view is responsible for updating a tag. It handles the rendering of the form,
    the validation of the form data, and the saving of the tag.

    Properties:
    form_class (Form): The form class used to validate the form data.
    template_name (str): The template used to render the form.
    model (Model): The model used to retrieve the tag instance.
    success_url (str): The URL to redirect to after the tag has been updated.

    Methods:
    get_form_kwargs(self): Retrieves the form kwargs, including the instance of the tag.
    form_valid(self, form): Saves the tag and redirects to the success URL.
    form_invalid(self, form): Renders the form with errors.
    get_context_data(self, **kwargs): Retrieves the context data, including the tag instance.
    """
    form_class = TagForm
    template_name = 'partials/tags/form.html'

    def get_form_kwargs(self):
        """
        Summary:
        Retrieves the form kwargs, including the instance of the tag.

        Parameters:
        None

        Returns:
        dict: A dictionary containing the form kwargs.
        """
        kwargs = super().get_form_kwargs()
        kwargs['instance'] = get_object_or_404(Tag, pk=self.kwargs['pk'], user=self.request.user)
        return kwargs

    def form_valid(self, form: Any):
        """
        Summary:
        Saves the tag and redirects to the success URL.

        Parameters:
        form (Any): The form containing the tag data.

        Returns:
        HttpResponse: A redirect response to the success URL after the tag is successfully updated.
        """
        form.save()
        messages.success(self.request, _("The tag has been updated successfully."))

        return redirect("/tags")

    def form_invalid(self, form: Any) -> HttpResponse:
        """
        Summary:
        Handles the case where the form is invalid by re-rendering the form with errors.

        This method is called when the form is invalid and it renders the form with errors in the template.

        Parameters:
        form (Any): The form containing the tag data.

        Returns:
        HttpResponse: The response to be sent after the form is successfully processed.
        """
        return render(self.request, 'partials/tags/form.html', {'form': form, 'edit': True})

    def get_context_data(self, **kwargs):
        """
        Summary:
        Retrieves the context data, including the tag instance.

        This method extends the default context data by adding the tag instance
        and a flag to indicate that this is an update, not a creation.

        Parameters:
        **kwargs (Any): Additional keyword arguments.

        Returns:
        dict: A dictionary containing the context data for rendering the tag update form.
        """
        context = super().get_context_data(**kwargs)
        context['edit'] = True
        self.tag = Tag.objects.get(pk=self.kwargs['pk'], user=self.request.user)
        return context

class TagDelete(LoginRequiredMixin, View):
    """
    Summary:
    This view handles the deletion of a tag. It retrieves the tag to be deleted,
    checks if the user owns the tag, and deletes the tag and its associated MoneyTags.

    Properties:
    model (Model): The model used to retrieve the tag instance.

    Methods:
    delete(self, request, *args, **kwargs): Handles the deletion of the tag by retrieving the tag instance,
                                            checking if the user owns the tag, and deleting the tag and its associated MoneyTags.
    """
    model = Tag

    def delete(self, request, *args, **kwargs):
        """
        Summary:
        Handles the deletion of a tag. It retrieves the tag to be deleted,
        checks if the user owns the tag, and deletes the tag and its associated MoneyTags.

        Returns:
        HttpResponse: A redirect response to the account's page after the tag is successfully deleted.
        """
        instance = self.model.objects.get(pk=self.kwargs['pk'])

        if(instance.user != request.user):
            return HttpResponseForbidden()
        
        with transaction.atomic():
            instance.money_tags.all().delete()
            instance.tag_history.all().delete()
            instance.delete()

        return render(request, 'partials/transactions/updated-balance.html')

class TagAssignment(LoginRequiredMixin, View):
    """
    Summary:
    This view manages the assignment of tags to an account. It retrieves the appropriate forms for each tag
    and prepares the context data needed for rendering the assignment form.

    Properties:
    template_name (str): The path to the template used for rendering the tag assignment form.

    Methods:
    get_forms(account, request=None): Retrieves the forms for each tag associated with the user and calculates the total amount assigned to each tag in the main currency.
    get_context_data(request=None): Constructs the context data required for rendering the template, including the account details, forms for tag assignment, and exchange rates.
    """

    template_name = 'partials/tags/assignment_form.html'

    def get_forms(self, account, request = None):
        """
        Summary:
        Retrieves the forms for each tag associated with the user and calculates the total amount assigned to each tag in the main currency.

        Parameters:
        account (Account): The account for which the forms are being retrieved.
        request (HttpRequest, optional): The request object containing the user data. Defaults to None.

        Returns:
        list[dict]: A list of dictionaries containing the form for each tag and the total amount assigned to each tag in the main currency.
        """
        tags = Tag.objects.filter(user=self.request.user)
        totals = MoneyTag.objects.filter(tag__in=tags.values_list('id', flat=True))
        forms = []

        with transaction.atomic():
            for tag in tags:
                instance = MoneyTag.objects.get(
                    tag=tag, account=account
                )

                forms.append({
                    'form': MoneyTagForm(request, instance=instance, prefix=tag.pk),
                    'total': sum([
                        x['total'] for x in 
                        convert_each(totals.filter(tag=tag).annotate(total=F('amount'), currency=F('account__currency'))
                                         .values('total', 'currency'), self.request.user.main_currency.currency.pk)
                    ])
                })

        return forms
    
    def get_context_data(self, request = None):
        """
        Summary:
        Constructs the context data required for rendering the template, including the account details, forms for tag assignment, and exchange rates.

        Parameters:
        request (HttpRequest, optional): The request object containing the user data. Defaults to None.

        Returns:
        dict[str, Any]: The context data that should be used to render the template.
        """
        
        context = {}
        context['account'] = get_object_or_404(Account.objects.select_related('currency'), pk=self.kwargs['pk'], owner=self.request.user)
        context['forms'] = self.get_forms(context['account'], request)
        main_currency = self.request.user.main_currency.currency
        exchange_rates = get_current_exchange_rates()

        context['exchange_rate'] = ExchangeRate.objects.filter(
            active=True, 
            currency1=main_currency, 
            currency2=context['account'].currency
        ).order_by('-date', '-id').first().exchange_rate if context['account'].currency != main_currency else Decimal('1.000000')

        total_account_ac = MoneyTag.objects.filter(account=context['account']).aggregate(
            total=Coalesce(Sum('amount'), Decimal('0.00'))
        )['total']
        account_balance_mc = convert_all(
            [{'total': context['account'].current_balance, 'currency': context['account'].currency.pk}],
            main_currency.pk, exchange_rates
        )
        total_account_mc = convert_all(
            [{'total': total_account_ac, 'currency': context['account'].currency.pk}],
            main_currency.pk, exchange_rates
        )
        total_tags_mc = convert_all(
            MoneyTag.objects.filter(
                tag__user=self.request.user, account__visible=True
            ).values(currency=F('account__currency__pk')).annotate(total=Sum('amount')),
            main_currency.pk, exchange_rates
        )

        context['totals'] = {
            'total_account': round(total_account_ac, 2),
            'total_tags': total_tags_mc,
            'not_assigned': account_balance_mc - total_account_mc,
            'not_assigned_ac': round(context['account'].current_balance - total_account_ac, 2),
        }
        return context

    def get(self, request, *args, **kwargs):
        """
        Summary:
        Handles GET requests by rendering the template with the context data.

        Returns:
        HttpResponse: The rendered template with the context data.
        """
        return render(request, self.template_name, self.get_context_data())

    def post(self, request, pk):
        """
        Summary:
        Handles POST requests by saving the data of the selected tags in the database and redirecting to the previous page.

        Returns:
        HttpResponse: A redirect response to the previous page after the form is successfully processed.
        """
        
        account = get_object_or_404(Account, pk=pk, owner=request.user)
        tags = Tag.objects.filter(user=self.request.user)

        with transaction.atomic():
            total_assigned_submitted = Decimal('0.00')
            processed_tags = []

            for tag in tags:
                money_tag, _created = MoneyTag.objects.get_or_create(tag=tag, account=account, defaults={'amount': Decimal('0.00')})
                if f"{tag.pk}-id" in request.POST:
                    form = MoneyTagForm(request.POST, instance=money_tag, prefix=tag.pk)
                    if form.is_valid():
                        val = form.cleaned_data.get('amount') or Decimal('0.00')
                        if val < 0:
                            messages.error(request, _("The amount for tag %(tag)s cannot be negative.") % {'tag': tag.name})
                            return render(request, self.template_name, self.get_context_data(request.POST))
                        total_assigned_submitted += val
                        processed_tags.append((form, money_tag))
                    else:
                        messages.error(request, _("An error has occurred while assigning your tags."))
                        return render(request, self.template_name, self.get_context_data(request.POST))
                else:
                    processed_tags.append((None, money_tag))

            if total_assigned_submitted > account.current_balance:
                messages.error(
                    request,
                    _("The total assigned amount (%(assigned)s %(code)s) cannot exceed the account balance (%(balance)s %(code)s).") % {
                        'assigned': f"{total_assigned_submitted:.2f}",
                        'balance': f"{account.current_balance:.2f}",
                        'code': account.currency.code,
                    }
                )
                return render(request, self.template_name, self.get_context_data(request.POST))

            for form, money_tag in processed_tags:
                if form:
                    form.save()
                else:
                    money_tag.amount = Decimal('0.00')
                    money_tag.save()
                update_tag_history(money_tag.tag.pk)
            
            messages.success(request, _("Your tags have been successfully updated."))            

        return redirect(f"/transactions/{account.pk}/")

def logout_view(request):
    """
    Summary:
    Logs out the user and redirects to the login page.

    Returns:
    HttpResponse: A redirect response to the login page after the user is logged out.
    """
    logout(request)
    return redirect("/login")

@login_required
def graph_by_accounts(request):
    """
    Summary:
    Retrieves the filtered and annotated account data in the form of a sorted
    list of dictionaries, where each dictionary contains the name, currency, and
    total balance of the account. The total balance is converted to the user's
    main currency.

    Parameters:
    request (HttpRequest): The request object.

    Returns:
    JsonResponse: A JSON response containing the sorted list of dictionaries.
    """
    accounts = AccountFilter(request.GET, queryset=Account.objects.filter(visible=True, owner=request.user).select_related('currency')).qs.annotate(total=F('current_balance')).values('name', 'currency', 'total')
    accounts = sorted(
        convert_each(
            accounts, request.user.main_currency.currency.pk
        ), 
        key=lambda x: x['total'], 
        reverse=True
    )

    return JsonResponse(accounts, safe=False)

@login_required
def graph_by_tags(request):
    """
    Summary:
    Retrieves a list of accounts with their total balance in the user's main currency.

    This method applies the AccountFilter to filter accounts that are visible and
    owned by the current user. It annotates each account with its current balance,
    converts the total balance to the user's main currency, and returns the data
    as a JSON response.

    Parameters:
    request (HttpRequest): The request object containing the user data and query parameters.

    Returns:
    JsonResponse: A JSON response containing a list of accounts with their name, 
    currency, and total balance in the user's main currency.
    """

    accounts = AccountFilter(request.GET, queryset=MoneyTag.objects.filter(account__visible=True, account__owner=request.user).select_related('currency')).qs.annotate(total=F('current_balance')).values('name', 'currency', 'total')
    accounts = convert_each(accounts, request.user.main_currency.currency.pk)

    return JsonResponse(accounts, safe=False)

@login_required
def daily_balance_graph(request, pk):
    """
    Summary:
    Generates a JSON response containing the daily balances of the specified account for the past 30 days.

    For each day in the past 30 days, this function calculates the balance by summing the transactions
    of the account. It considers transaction types to adjust the balance accordingly and then returns
    the result as a JSON response.

    Parameters:
    request (HttpRequest): The request object.
    pk (int): The primary key of the account whose daily balances are to be calculated.

    Returns:
    JsonResponse: A JSON response containing a list of dictionaries, each with the date and the balance
    for that day.
    """

    account = get_object_or_404(Account, pk=pk, owner=request.user)
    today = datetime.date.today()

    balances = []    
    total_difference = 0
    current_balance = account.current_balance
    for n in range(30):
        day = today - datetime.timedelta(days=n)
        current_balance += total_difference
        balances.append({
            'date': day,
            'balance': current_balance
        })

        total_difference = sum(
            -amount if transaction_type == '+' else +amount 
            for amount, transaction_type in 
            account.transaction_from_account.filter(date__day=day.day, date__month=day.month, date__year=day.year).values_list('amount', 'transaction_type')
        )
    balances.reverse()

    return JsonResponse(balances, safe=False)

@login_required
def tag_graph_by_account(request, pk):
    """
    Summary:
    Generates a JSON response containing the balance for each tag associated with a specified account.

    This function retrieves all MoneyTags associated with the given account and calculates their
    balances. It includes the available balance that is not assigned to any tag, labeling it as
    "AVAILABLE". The results are sorted by balance in descending order and returned as a JSON response.

    Parameters:
    request (HttpRequest): The request object.
    pk (int): The primary key of the account for which the tag balances are to be calculated.

    Returns:
    JsonResponse: A JSON response containing the balances of each tag and the available balance.
    """

    account = get_object_or_404(Account, pk=pk, owner=request.user)
    
    balances = []
    money_tags = MoneyTag.objects.filter(account=account).values('tag__name', 'amount') 
    for tag in money_tags:
        balance = tag['amount']
        name = tag['tag__name']
        if balance > 0:
            balances.append({'tag': name, 'balance': balance})

    available_money = account.current_balance - sum([tag['amount'] for tag in money_tags])
    if available_money > 0:
        balances.append({'tag': "AVAILABLE", 'balance': available_money})

    balances.sort(key=lambda x: x['balance'], reverse=True)

    return JsonResponse(balances, safe=False)

# Password Views

class ChangePasswordView(LoginRequiredMixin, FormView):
    """
    Summary:
    A view for changing the password of the user.

    Properties:
    template_name (str): The template to render for this view.
    form_class (Form): The form class to validate the password change.

    Methods:
    get(self, request): Handles the GET request by rendering the template with the form.
    form_valid(self, form): Handles the successful submission of the form by changing the user's password and redirecting to the login page.
    form_invalid(self, form): Handles the unsuccessful submission of the form by re-rendering the template with the form and its errors.
    """
    
    template_name = 'partials/user_management/change_password.html'
    form_class = ChangePasswordForm

    def get(self, request):
        """
        Summary:
        Handles the GET request by rendering the password change form template.

        This method retrieves the form instance and renders the template with the form as context data.

        Parameters:
        request (HttpRequest): The request object containing the user data and HTTP method.

        Returns:
        HttpResponse: The response object containing the rendered template with the form.
        """
        form = self.get_form()
        return render(request, self.template_name, {'form': form})

    def form_valid(self, form):
        """
        Summary:
        Handles the successful submission of the form by changing the user's password and redirecting to the login page.

        This method retrieves the user instance and checks if the provided current password matches the user's current password.
        If it does, it changes the user's password to the new one and saves the changes.
        It adds a success message to the messages and redirects to the login page with a 201 status code.
        If the current password does not match, it displays an error message and renders the template with the form and its errors.

        Returns:
        HttpResponse: The response object containing the rendered template with the form or a redirect to the login page.
        """
        user = self.request.user
        if user.check_password(form.cleaned_data['current_password']):
            user.set_password(form.cleaned_data['new_password'])
            user.save()
            messages.success(self.request, _('Password changed successfully! Now log in again'))
            
            response = HttpResponse(status=201)
            response['HX-Location'] = reverse('login')
            return response
        else:
            messages.error(self.request, _('The current password you introduced is not correct.'))
            return self.form_invalid(form)

    def form_invalid(self, form):
        """
        Summary:
        Handles the case where the form submission fails validation by rendering the form template with error messages.

        This method checks if the new password and repeat password fields match. If they do not,
        it adds an error message indicating the mismatch. It renders the form template with the existing form data
        and errors to allow the user to correct the input.

        Parameters:
        form (Any): The form containing the submitted data that failed validation.

        Returns:
        HttpResponse: The response object containing the rendered template with the form and its errors.
        """

        if form.cleaned_data['new_password'] != form.cleaned_data['repeat_password']:
            messages.error(self.request, _('The new passwords do not match.'))
    
        return render(self.request, self.template_name, {'form': form})

class HistoricBalanceListView(GeneralListView):
    """
    Summary:
    This view is responsible for listing the historic balances of the user's accounts. It filters 
    the historic balances based on year and month and supports pagination.

    Properties:
    - filter_class (Type[FilterSet]): The filter class used to filter the historic balances.
    - model (Model): The Django model `HistoricBalance` used to retrieve and display historic balance data.
    - template_name (str): The template used to render the historic balance list.
    - paginate_by (int): The number of items to display per page.

    Methods:
    - get_queryset(self): Retrieves the filtered queryset of historic balances visible to the user.
    - get_context_data(self, **kwargs): Retrieves the context data necessary for rendering the historic balance list view.
    """

    filter_class = HistoricBalanceFilter
    model = HistoricBalance
    template_name = 'partials/accounts/historic-balance.html'
    paginate_by = 100

    def get_queryset(self):
        """
        Retrieves the filtered queryset of historic balances visible to the user.

        This method extends the default method by using the filter class to filter the historic
        balances based on the year and month provided in the request GET parameters. If the year
        and month are not provided, it defaults to the current year and month.

        Returns:
        QuerySet[HistoricBalance]: The filtered queryset of historic balances visible to the user.
        """
        current_year = datetime.date.today().year
        current_month = datetime.date.today().month
        
        query_dict = self.request.GET.copy()
        
        if 'year' not in query_dict:
            query_dict['year'] = str(current_year)
        if 'month' not in query_dict:
            query_dict['month'] = str(current_month)
        
        return self.filter_class(
            query_dict,
            request=self.request,
            queryset=self.model.objects.select_related('account', 'account__currency').filter(
                account__owner=self.request.user, account__visible=True
            ).order_by('account__name')
        )
    
    def get_context_data(self, **kwargs):
        """
        Summary:
        Retrieves the context data necessary for rendering the historic balance list view.

        This method extends the default method by retrieving the filtered queryset of historic balances
        visible to the user. It annotates the queryset with the sum of all the income and expenses of the
        transactions associated with each account. It also annotates the queryset with the total sum of
        all the income and expenses of the transactions that do not have an account associated. The sums
        are converted to the user's main currency before being added to the context data.

        Parameters:
        kwargs (dict): Additional keyword arguments passed to the method.

        Returns:
        dict[str, Any]: The context data necessary for rendering the historic balance list view.
        """
        context = super().get_context_data(**kwargs)

        today = datetime.date.today()
        selected_year = int(self.request.GET.get('year') or today.year)
        selected_month = int(self.request.GET.get('month') or today.month)
        month_end = datetime.date(selected_year, selected_month, calendar.monthrange(selected_year, selected_month)[1])
        exchange_rates = get_exchange_rates_as_of(month_end)
        main_currency_pk = self.request.user.main_currency.currency.pk

        context['filter'] = self.filter_class(
            self.request.GET if self.request.GET else {
                'year': str(selected_year),
                'month': str(selected_month)
            },
            request=self.request
        )

        hb_rows = []
        for obj in context['object_list']:
            month_txs = list(Transaction.objects.filter(
                from_account=obj.account,
                date__year=obj.year,
                date__month=obj.month,
                hold=False,
                opening=False,
            ).values('amount', 'from_account__currency', 'date', 'exchange_rate', 'transaction_type', 'internal'))

            in_txs = [t for t in month_txs if t['transaction_type'] == '+']
            out_txs = [t for t in month_txs if t['transaction_type'] == '-']
            int_in_txs = [t for t in in_txs if t['internal']]
            int_out_txs = [t for t in out_txs if t['internal']]
            ext_in_txs = [t for t in in_txs if not t['internal']]
            ext_out_txs = [t for t in out_txs if not t['internal']]

            hb_rows.append({
                'balance': convert_all(
                    [{'total': obj.balance, 'currency': obj.account.currency.pk}],
                    main_currency_pk, exchange_rates
                ),
                'total_in': convert_all_transactions_amounts_to_main_currency_precisely(in_txs, main_currency_pk),
                'total_out': convert_all_transactions_amounts_to_main_currency_precisely(out_txs, main_currency_pk),
                'total_internal_in': convert_all_transactions_amounts_to_main_currency_precisely(int_in_txs, main_currency_pk),
                'total_internal_out': convert_all_transactions_amounts_to_main_currency_precisely(int_out_txs, main_currency_pk),
                'total_external_in': convert_all_transactions_amounts_to_main_currency_precisely(ext_in_txs, main_currency_pk),
                'total_external_out': convert_all_transactions_amounts_to_main_currency_precisely(ext_out_txs, main_currency_pk),
                'obj': obj
            })

        context['object_list'] = hb_rows

        # add the sum of all the expenses and income of the transactions that do not have an account
        # please assume these are in main currency
        transactions_without_account = Transaction.objects.filter(
            user=self.request.user,
            from_account__isnull=True,
            date__year=int(self.request.GET.get('year', datetime.date.today().year)),
            date__month=int(self.request.GET.get('month', datetime.date.today().month)),
            hold=False,
            opening=False
        ).aggregate(
            total_in=Sum(
                Case(
                    When(transaction_type='+', then='amount'),
                    default=Decimal(0.00)
                ),
                output_field=DecimalField()
            ),
            total_out=Sum(
                Case(
                    When(transaction_type='-', then='amount'),
                    default=Decimal(0.00)
                ),
                output_field=DecimalField()
            )
        )

        context['totals'] = {
            'total_balance': sum(obj['balance'] for obj in context['object_list']),
            'total_in': sum(obj['total_in'] for obj in context['object_list']),
            'total_out': sum(obj['total_out'] for obj in context['object_list']),
            'total_internal_in': sum(obj['total_internal_in'] for obj in context['object_list']),
            'total_internal_out': sum(obj['total_internal_out'] for obj in context['object_list']),
            'total_external_in': sum(obj['total_external_in'] for obj in context['object_list']),
            'total_external_out': sum(obj['total_external_out'] for obj in context['object_list'])
        }

        context['totals']['total_in'] += transactions_without_account['total_in'] or 0
        context['totals']['total_out'] += abs(transactions_without_account['total_out']) if transactions_without_account['total_out'] != None else 0
        context['totals']['total_external_in'] += transactions_without_account['total_in'] or 0
        context['totals']['total_external_out'] += abs(transactions_without_account['total_out']) if transactions_without_account['total_out'] != None else 0
        context['exchange_diffs'] = transactions_without_account 
        context['total_exchange_diff'] = (context['exchange_diffs']['total_in'] or 0) - (context['exchange_diffs']['total_out'] or 0)

        context['total_cash_flow'] = context['totals']['total_in'] - context['totals']['total_out']

        return context
    
class TransferCreationView(TransactionCreation):
    """
    Summary:
    This class is a Django View that handles the creation of transfer transactions between accounts.

    Properties:
    template_name (str): The template used to render the transfer form.
    form_class (Form): The form class used to create a transfer transaction.

    Methods:
    get_form(self, form_class=None): Returns an instance of the form class initialized with the current date.
    get(self, request, *args, **kwargs): Renders the transfer form template with the form and account data.
    post(self, request, *args, **kwargs): Processes the transfer transaction by updating the accounts and handling the conversion and fees.
    """

    template_name = 'partials/transactions/transfer_form.html'
    form_class = TransferForm

    def get_form(self, form_class = None):
        """
        Returns an instance of the form class initialized with the current date.

        Parameters:
        form_class (Form): The form class to be used.

        Returns:
        Form: The instance of the form class initialized with the current date.
        """
        form = self.form_class({
            'pk': self.kwargs['pk'],
            'user': self.request.user
        }, initial={
            'date': datetime.datetime.now().strftime('%Y-%m-%d %H:%M:%S'),
        })
        form.fields['tag'].queryset = Tag.objects.filter(user=self.request.user)
        form.fields['tag'].empty_label = '--------------------'
        return form

    def get(self, request, *args, **kwargs):
        """
        Summary:
        Renders the transfer form template with the form and account data.

        Parameters:
        request (HttpRequest): The request object.
        *args (list): Additional positional arguments.
        **kwargs (dict): Additional keyword arguments.

        Returns:
        HttpResponse: The rendered template as a response.
        """
        return render(request, self.template_name, {'form': self.get_form(), 'account': get_object_or_404(Account, pk=self.kwargs['pk'], owner=request.user)})
    
    def post(self, request, *args, **kwargs):
        """
        Summary:
        Processes the transfer transaction by updating the accounts and handling the conversion and fees.

        Parameters:
        request (HttpRequest): The request object.
        *args (list): Additional positional arguments.
        **kwargs (dict): Additional keyword arguments.

        Returns:
        HttpResponse: A redirect response after the form is successfully processed.
        """
        try:
            with transaction.atomic():
                from_account = get_object_or_404(Account, pk=self.kwargs['pk'], owner=request.user)
                to_account = get_object_or_404(Account, pk=request.POST.get('to_account'), owner=request.user)
                tag_id = request.POST.get('tag')
                if tag_id and tag_id != '':
                    get_object_or_404(Tag, pk=tag_id, user=request.user)
                deduce_tag_id = request.POST.get('deduce_from_tag')
                if deduce_tag_id and deduce_tag_id != '':
                    get_object_or_404(Tag, pk=deduce_tag_id, user=request.user)

                raw_amount = (request.POST.get('amount') or '').strip()
                if not raw_amount:
                    raise ValueError("Sent amount is required.")
                try:
                    base_amount = Decimal(raw_amount)
                except Exception:
                    raise ValueError("Sent amount must be a valid number.")
                if base_amount <= 0:
                    raise ValueError("Sent amount must be greater than zero.")

                base_amount_converted = convert_all(
                    [{'total': base_amount, 'currency': from_account.currency.pk}],
                    to_account.currency.pk
                )
                if not base_amount_converted or base_amount_converted <= 0:
                    raise ValueError("Could not convert the sent amount to the destination currency (converted amount is zero).")

                raw_received = (request.POST.get('received_amount') or '').strip()
                if not raw_received:
                    raise ValueError("Received amount is required.")
                try:
                    received_amount = Decimal(raw_received)
                except Exception:
                    raise ValueError("Received amount must be a valid number.")
                if received_amount <= 0:
                    raise ValueError("Received amount must be greater than zero.")

                transformed_received = round(received_amount * base_amount / base_amount_converted, 2)
                
                fee = round(base_amount - transformed_received, 2)

                if(fee < 0):
                    fee_converted = (-fee) * base_amount_converted / base_amount

                pctg = round(fee / base_amount * 100, 2)
                date = datetime.datetime.now()

                def _format_form_errors(errors):
                    parts = []
                    for field, msgs in errors.items():
                        parts.append(f"{field}: {', '.join(str(m) for m in msgs)}")
                    return "; ".join(parts)

                receive_transaction = TransactionForm({
                    'description': request.POST.get('description'),
                    'reference': request.POST.get('reference'),
                    'amount': round(received_amount, 2) if fee >= 0 else round(received_amount - fee_converted, 2),
                    'transaction_type': '+',
                    'from_account': to_account.pk,
                    'internal': True,
                    'hold': False,
                    'tag': request.POST.get('tag') if request.POST.get('tag') and request.POST.get('tag') != '' else None,
                    'date': date,
                })

                if(receive_transaction.is_valid()):
                    self.form_valid(receive_transaction, to_account.pk)
                else:
                    raise ValueError(f"Receive transaction invalid: {_format_form_errors(receive_transaction.errors)}")
                
                send_transaction = TransactionForm({
                    'description': request.POST.get('description'),
                    'reference': request.POST.get('reference'),
                    'amount': transformed_received if fee >= 0 else base_amount,
                    'transaction_type': '-',
                    'from_account': from_account.pk,
                    'internal': True,
                    'hold': False,
                    'tag': request.POST.get('tag') if request.POST.get('tag') and request.POST.get('tag') != '' else None,
                    'date': date,
                }, request.FILES)

                if(send_transaction.is_valid()):
                    self.form_valid(send_transaction, from_account.pk)
                else:
                    raise ValueError(f"Send transaction invalid: {_format_form_errors(send_transaction.errors)}")
                
                if(fee > 0):
                    fee_transaction = TransactionForm({
                        'description': f"Transfer fee {pctg}%", 
                        'reference': request.POST.get('reference'),
                        'amount': fee,
                        'transaction_type': '-',
                        'from_account': from_account.pk,
                        'internal': False,
                        'hold': False,
                        'tag': request.POST.get('deduce_from_tag'),
                        'date': date,
                    })

                    if(fee_transaction.is_valid()):
                        self.form_valid(fee_transaction, from_account.pk)
                    else:
                        raise ValueError(f"Fee transaction invalid: {_format_form_errors(fee_transaction.errors)}")
                elif(fee < 0):                   
                    fee_transaction = TransactionForm({
                        'description': f"Transfer extra {abs(pctg)}%", 
                        'reference': request.POST.get('reference'),
                        'amount': round(fee_converted, 2),
                        'transaction_type': '+',
                        'from_account': to_account.pk,
                        'internal': False,
                        'hold': False,
                        'tag': request.POST.get('deduce_from_tag'),
                        'date': date,
                    })

                    if(fee_transaction.is_valid()):
                        self.form_valid(fee_transaction, to_account.pk)
                    else:
                        raise ValueError(f"Fee transaction invalid: {_format_form_errors(fee_transaction.errors)}")
        except Exception as e:
            storage = messages.get_messages(request)
            for _msg in storage:
                storage.used = True
            messages.error(request, f"{_('Transfer failed')}: {e}")
            failed_form = self.form_class({
                'pk': self.kwargs['pk'],
                'user': request.user,
            }, data=request.POST)
            failed_form.fields['tag'].queryset = Tag.objects.filter(user=request.user)
            failed_form.fields['tag'].empty_label = '--------------------'
            failed_form.is_valid()
            account = get_object_or_404(Account, pk=self.kwargs['pk'], owner=request.user)
            return render(request, self.template_name, {'form': failed_form, 'account': account})
        
        storage = messages.get_messages(request)
        for _msg in storage:
            storage.used = True
            
        messages.success(request, _("The transfer was successful."))
        redirect_url = f"/transactions/{self.kwargs['pk']}/"
        if request.headers.get('HX-Request'):
            return HttpResponse(status=204, headers={'HX-Redirect': redirect_url})
        return redirect(redirect_url)
    
@login_required
def transfer_update(request, pk):
    """
    Summary:
    This view is used to update a transfer form based on the sent and received amounts.
    It calculates the final balance for both accounts, the effective exchange rate, and
    the fee for the transfer.

    Parameters:
    request (HttpRequest): The request object containing the sent and received amounts.
    pk (int): The primary key of the account that is making the transfer.

    Returns:
    HttpResponse: A rendered template containing the updated form data.
    """
    if(request.method != 'GET' or not request.GET.get('to_account') or not request.GET.get('amount')):
        return HttpResponseBadRequest("Invalid request method or missing parameters.")
   
    from_account = get_object_or_404(Account, pk=pk, owner=request.user)

    to_account = get_object_or_404(Account, pk=request.GET.get('to_account'), owner=request.user)
    to_acc_currency = to_account.currency

    # sent and conversion
    raw_amount = (request.GET.get('amount') or '').strip()
    try:
        sent_money = Decimal(raw_amount) if raw_amount else Decimal('0')
    except Exception:
        return HttpResponseBadRequest("Invalid sent amount.")
    if sent_money <= 0:
        return HttpResponseBadRequest("Sent amount must be greater than zero.")

    converted_sent = convert_all(
        [{'total': sent_money, 'currency': from_account.currency.pk}],
        to_account.currency.pk
    )
    
    # if there is a received in the request, keep it, else assume converted_sent
    raw_rec = (request.GET.get('received_amount') or '').strip()
    try:
        rec_amount = Decimal(raw_rec) if raw_rec else Decimal('0')
    except Exception:
        rec_amount = Decimal('0')

    if rec_amount and rec_amount > 0:
        discounted_received = converted_sent - rec_amount
    else:
        rec_amount = converted_sent
        discounted_received = 0
    
    final_from = from_account.current_balance - sent_money
    final_to = to_account.current_balance + rec_amount

    fee = 0
    if(discounted_received):
        fee = convert_all(
            [{'total': discounted_received, 'currency': to_account.currency.pk}],
            from_account.currency.pk
        )

    if(fee <= 0):
        fee = 0

    effective_exchange_rate = (sent_money / rec_amount) if rec_amount else Decimal('0')

    return render(request, 'partials/transactions/transfer_update.html', {
        'from_account': from_account,
        'sent_money': sent_money,
        'to_account': to_account,
        'to_acc_currency': to_acc_currency,
        'rec_amount': rec_amount,
        'fee': fee,
        'final_from': final_from,
        'final_to': final_to,
        'effective_exchange_rate': effective_exchange_rate,
        'discounted_received': discounted_received
    })

@login_required
def set_tag_amount(request, tag_id):
    """
    Summary:
    Sets the amount for a specified tag in a given account.

    This function reallocates funds of a specified tag from other accounts to the
    destination account, ensuring that the destination account has sufficient
    unassigned balance and never leaves any account or tag with negative funds.

    Parameters:
    request (HttpRequest): The request object containing POST data with the account ID and optional amount.
    tag_id (uuid): The primary key of the tag whose amount is to be set.

    Returns:
    HttpResponse: Redirects to the tags page upon success or failure.
    """
    if request.method != 'POST':
        messages.error(request, _("Invalid request method."))
        return redirect('/tags/')

    tag = Tag.objects.filter(pk=tag_id, user=request.user).first()
    if not tag:
        return HttpResponseForbidden()

    dest_account_id = request.POST.get('account')
    if not dest_account_id:
        messages.error(request, _("Destination account is required."))
        return redirect('/tags/')

    dest_account = Account.objects.filter(pk=dest_account_id, owner=request.user, visible=True).select_related('currency').first()
    if not dest_account:
        messages.error(request, _("The destination account does not exist or you do not have permission to access it."))
        return redirect('/tags/')

    try:
        with transaction.atomic():
            dest_assigned = MoneyTag.objects.filter(account=dest_account).aggregate(total=Sum('amount'))['total'] or Decimal('0.00')
            dest_available = max(Decimal('0.00'), dest_account.current_balance - dest_assigned)

            if dest_available <= 0:
                messages.error(request, _("Cannot allocate funds to %(account)s: the account has no available unassigned balance.") % {'account': dest_account.name})
                return redirect('/tags/')

            source_money_tags = MoneyTag.objects.filter(tag=tag, amount__gt=0).exclude(account=dest_account).select_related('account', 'account__currency')
            if not source_money_tags.exists():
                messages.error(request, _("The tag %(tag)s has no funds in other accounts to reallocate.") % {'tag': tag.name})
                return redirect('/tags/')

            # Calculate total source funds converted to destination account currency
            total_source_in_dest = Decimal('0.00')
            for smt in source_money_tags:
                converted = convert_all([{'total': smt.amount, 'currency': smt.account.currency.pk}], dest_account.currency.pk)
                total_source_in_dest += Decimal(str(round(converted, 2)))

            amount_input = request.POST.get('amount')
            if amount_input and amount_input.strip():
                try:
                    requested_amount = Decimal(amount_input.strip())
                except Exception:
                    messages.error(request, _("Invalid amount specified."))
                    return redirect('/tags/')

                if requested_amount <= 0:
                    messages.error(request, _("Amount must be greater than zero."))
                    return redirect('/tags/')

                if requested_amount > dest_available:
                    messages.error(
                        request,
                        _("The requested amount (%(req)s %(code)s) exceeds %(account)s's available unassigned balance (%(avail)s %(code)s).") % {
                            'req': requested_amount,
                            'code': dest_account.currency.code,
                            'account': dest_account.name,
                            'avail': f"{dest_available:.2f}",
                        }
                    )
                    return redirect('/tags/')

                if requested_amount > total_source_in_dest:
                    messages.error(
                        request,
                        _("The requested amount (%(req)s %(code)s) exceeds total funds available in other accounts for tag %(tag)s (%(avail)s %(code)s).") % {
                            'req': requested_amount,
                            'code': dest_account.currency.code,
                            'tag': tag.name,
                            'avail': f"{total_source_in_dest:.2f}",
                        }
                    )
                    return redirect('/tags/')

                amount_to_transfer = requested_amount
            else:
                amount_to_transfer = min(total_source_in_dest, dest_available)

            if amount_to_transfer <= 0:
                messages.error(request, _("No funds could be reallocated."))
                return redirect('/tags/')

            # Deduct amount_to_transfer from source accounts
            remaining_to_deduct = amount_to_transfer
            for smt in source_money_tags:
                if remaining_to_deduct <= 0:
                    break

                smt_in_dest = Decimal(str(round(convert_all([{'total': smt.amount, 'currency': smt.account.currency.pk}], dest_account.currency.pk), 2)))
                if smt_in_dest <= 0:
                    continue

                if smt_in_dest <= remaining_to_deduct:
                    deduct_dest = smt_in_dest
                    smt.amount = Decimal('0.00')
                    smt.save()
                    remaining_to_deduct -= deduct_dest
                else:
                    deduct_source = Decimal(str(round(convert_all([{'total': remaining_to_deduct, 'currency': dest_account.currency.pk}], smt.account.currency.pk), 2)))
                    deduct_source = min(deduct_source, smt.amount)
                    smt.amount -= deduct_source
                    smt.save()
                    remaining_to_deduct = Decimal('0.00')

            dest_mt, _created = MoneyTag.objects.get_or_create(tag=tag, account=dest_account, defaults={'amount': Decimal('0.00')})
            dest_mt.amount += amount_to_transfer
            dest_mt.save()

            update_tag_history(tag.pk)
            messages.success(request, _("Successfully reallocated %(amount)s %(code)s of %(tag)s to %(account)s.") % {
                'amount': f"{amount_to_transfer:.2f}",
                'code': dest_account.currency.code,
                'tag': tag.name,
                'account': dest_account.name,
            })
            return redirect('/tags/')
    except Exception as e:
        print(str(e))
        messages.error(request, _("An error has occurred while reallocating the tag funds."))
        return redirect('/tags/')
  
@login_required
def reassign_tag(request, tag_id):
    """
    Summary:
    Reassigns a tag to another tag by moving the amounts in MoneyTags
    from the source tag to the destination tag within each account.

    Parameters:
    request (HttpRequest): The request object containing POST data with the destination tag ID (tag2_id).
    tag_id (uuid): The primary key of the tag to be reassigned.

    Returns:
    HttpResponse: Redirects to the tags page upon success or failure.
    """
    if request.method != 'POST':
        messages.error(request, _("Invalid request method."))
        return redirect('/tags/')

    tag = Tag.objects.filter(pk=tag_id, user=request.user).first()
    if not tag:
        return HttpResponseForbidden()

    tag2_id = request.POST.get('tag2_id')
    if not tag2_id:
        messages.error(request, _("Destination tag is required."))
        return redirect('/tags/')

    tag2 = Tag.objects.filter(pk=tag2_id, user=request.user).first()
    if not tag2:
        messages.error(request, _("Destination tag not found."))
        return redirect('/tags/')

    if tag.pk == tag2.pk:
        messages.warning(request, _("Source and destination tags are the same."))
        return redirect('/tags/')

    try:
        with transaction.atomic():
            money_tags1 = MoneyTag.objects.filter(tag=tag, amount__gt=0).select_related('account')
            total_reassigned = Decimal('0.00')
            for mt1 in money_tags1:
                mt2, _created = MoneyTag.objects.get_or_create(
                    tag=tag2, account=mt1.account, defaults={'amount': Decimal('0.00')}
                )
                mt2.amount += mt1.amount
                total_reassigned += mt1.amount
                mt2.save()
                mt1.amount = Decimal('0.00')
                mt1.save()

            update_tag_history(tag.pk)
            update_tag_history(tag2.pk)

            messages.success(request, _("Successfully reassigned tag %(tag1)s to %(tag2)s.") % {'tag1': tag.name, 'tag2': tag2.name})
    except Exception as e:
        print(str(e))
        messages.error(request, _("An error has occurred while reassigning the tag."))

    return redirect('/tags/')

class ExchangeRateListView(LoginRequiredMixin, ListView):
    model = ExchangeRate
    template_name = 'partials/exchange_rate/list.html'
    filter_class = ExchangeRateFilter
    
    def get_filter_params(self):
        get_copy = self.request.GET.copy()
        get_copy['date'] = ExchangeRate.objects.filter(active=True).order_by('-date').first().date.strftime('%Y-%m-%d') if not self.request.GET.get('date') else self.request.GET.get('date')
        return get_copy
    
    def get_queryset(self):
        return self.filter_class(self.get_filter_params(), queryset=ExchangeRate.objects.all()).qs
    
    def get_context_data(self, **kwargs):
        context = super().get_context_data(**kwargs)
        context['filter'] = self.filter_class(self.get_filter_params(), queryset=self.get_queryset())
        currencies = list(Currency.objects.all().order_by('code'))
        context['currencies'] = currencies

        # Default historical pair: VES per 1 USD (or user's main currency)
        main_currency = self.request.user.main_currency.currency
        ves = next((c for c in currencies if c.code == 'VES'), None)
        usd = next((c for c in currencies if c.code == 'USD'), None)
        default_c2 = usd or main_currency
        default_c1 = ves if (ves and ves != default_c2) else next((c for c in currencies if c != default_c2), default_c2)
        context['default_c1_pk'] = default_c1.pk if default_c1 else ''
        context['default_c2_pk'] = default_c2.pk if default_c2 else ''
        context['main_currency'] = main_currency

        # User liquidity grouped by currency (visible accounts only, read-only)
        exchange_rates = get_current_exchange_rates()
        user_accounts = list(
            Account.objects.filter(owner=self.request.user, visible=True)
            .select_related('currency')
            .annotate(assigned_total=Coalesce(Sum('accounts_money_tags__amount'), Decimal('0.00')))
        )

        liq_map = {}
        for acc in user_accounts:
            c = acc.currency
            entry = liq_map.setdefault(c.pk, {
                'currency': c,
                'balance_native': Decimal('0.00'),
                'assigned_native': Decimal('0.00'),
                'accounts_count': 0,
            })
            entry['balance_native'] += Decimal(acc.current_balance or 0)
            entry['assigned_native'] += Decimal(acc.assigned_total or 0)
            entry['accounts_count'] += 1

        liquidity_rows = []
        total_liquidity_mc = Decimal('0.00')
        for c_pk, entry in liq_map.items():
            bal_mc = convert_all([{'total': entry['balance_native'], 'currency': c_pk}], main_currency.pk, exchange_rates)
            assigned_mc = convert_all([{'total': entry['assigned_native'], 'currency': c_pk}], main_currency.pk, exchange_rates)
            avail_native = entry['balance_native'] - entry['assigned_native']
            total_liquidity_mc += bal_mc
            liquidity_rows.append({
                'currency': entry['currency'],
                'accounts_count': entry['accounts_count'],
                'balance_native': round(entry['balance_native'], 2),
                'assigned_native': round(entry['assigned_native'], 2),
                'available_native': round(avail_native, 2),
                'balance_mc': bal_mc,
                'assigned_mc': assigned_mc,
                'available_mc': bal_mc - assigned_mc,
            })

        # Compute consistent grand total using unrounded grouped conversion
        total_liquidity_mc = convert_all(
            [{'total': e['balance_native'], 'currency': c_pk} for c_pk, e in liq_map.items()],
            main_currency.pk,
            exchange_rates,
        )
        for row in liquidity_rows:
            row['share_pct'] = round((row['balance_mc'] / total_liquidity_mc) * Decimal('100'), 1) if total_liquidity_mc > 0 else Decimal('0.0')

        liquidity_rows.sort(key=lambda r: r['balance_mc'], reverse=True)
        context['liquidity_rows'] = liquidity_rows
        context['total_liquidity_mc'] = total_liquidity_mc
        context['liquidity_chart_data'] = {
            'currency': main_currency.code,
            'labels': [r['currency'].code for r in liquidity_rows if r['balance_mc'] > 0],
            'values': [float(r['balance_mc']) for r in liquidity_rows if r['balance_mc'] > 0],
            'native': [f"{r['currency'].code} {r['balance_native']:,.2f}" for r in liquidity_rows if r['balance_mc'] > 0],
        }
        return context


@login_required
def exchange_rate_history_api(request):
    """
    Read-only JSON endpoint returning the deduplicated chronological exchange rate history
    between two selected currencies (1 currency2 = rate * currency1), plus summary stats.
    """
    c1_pk = request.GET.get('currency1')
    c2_pk = request.GET.get('currency2')
    if not c1_pk or not c2_pk:
        return JsonResponse({'success': False, 'error': _('Please select both currencies.')}, status=400)

    try:
        c1 = Currency.objects.get(pk=c1_pk)
        c2 = Currency.objects.get(pk=c2_pk)
    except (Currency.DoesNotExist, ValueError):
        return JsonResponse({'success': False, 'error': _('Invalid currency selection.')}, status=400)

    if c1.pk == c2.pk:
        return JsonResponse({
            'success': True,
            'currency1': {'id': c1.pk, 'code': c1.code, 'name': c1.name},
            'currency2': {'id': c2.pk, 'code': c2.code, 'name': c2.name},
            'points': [],
            'stats': None,
            'message': _('Select two different currencies to compare.'),
        })

    qs = ExchangeRate.objects.filter(currency1=c1, currency2=c2)
    date_from = request.GET.get('date_from')
    date_until = request.GET.get('date_until')
    if date_from:
        qs = qs.filter(date__gte=date_from)
    if date_until:
        qs = qs.filter(date__lte=date_until)

    # Deduplicate to one deterministic point per date (latest active/id on that date)
    rows = qs.order_by('-date', '-active', '-id').values('date', 'exchange_rate', 'active')
    by_date = {}
    for row in rows:
        d_str = row['date'].strftime('%Y-%m-%d')
        if d_str not in by_date:
            by_date[d_str] = row

    sorted_dates = sorted(by_date.keys())
    points = [
        {'date': d, 'rate': float(by_date[d]['exchange_rate']), 'active': by_date[d]['active']}
        for d in sorted_dates
    ]

    if not points:
        # Fallback: invert reverse pair (currency2 -> currency1) if direct pair has no rows
        rev_qs = ExchangeRate.objects.filter(currency1=c2, currency2=c1)
        if date_from:
            rev_qs = rev_qs.filter(date__gte=date_from)
        if date_until:
            rev_qs = rev_qs.filter(date__lte=date_until)
        rev_rows = rev_qs.order_by('-date', '-active', '-id').values('date', 'exchange_rate', 'active')
        for row in rev_rows:
            if not row['exchange_rate']:
                continue
            d_str = row['date'].strftime('%Y-%m-%d')
            if d_str not in by_date:
                by_date[d_str] = {
                    'date': row['date'],
                    'exchange_rate': Decimal('1') / Decimal(row['exchange_rate']),
                    'active': row['active'],
                }
        sorted_dates = sorted(by_date.keys())
        points = [
            {'date': d, 'rate': round(float(by_date[d]['exchange_rate']), 6), 'active': by_date[d]['active']}
            for d in sorted_dates
        ]

    stats = None
    if points:
        rates = [Decimal(str(by_date[d]['exchange_rate'])) for d in sorted_dates]
        first_rate = rates[0]
        last_rate = rates[-1]
        min_rate = min(rates)
        max_rate = max(rates)
        avg_rate = sum(rates, Decimal('0')) / Decimal(len(rates))
        change_abs = last_rate - first_rate
        change_pct = ((change_abs / first_rate) * Decimal('100')) if first_rate > 0 else Decimal('0')
        stats = {
            'count': len(points),
            'first_date': sorted_dates[0],
            'last_date': sorted_dates[-1],
            'first_rate': round(float(first_rate), 6),
            'last_rate': round(float(last_rate), 6),
            'min_rate': round(float(min_rate), 6),
            'max_rate': round(float(max_rate), 6),
            'avg_rate': round(float(avg_rate), 6),
            'change_abs': round(float(change_abs), 6),
            'change_pct': round(float(change_pct), 2),
        }

    return JsonResponse({
        'success': True,
        'currency1': {'id': c1.pk, 'code': c1.code, 'name': c1.name},
        'currency2': {'id': c2.pk, 'code': c2.code, 'name': c2.name},
        'points': points,
        'stats': stats,
    })

def calculate_all_users_balances():
    """
    Computes total balance across visible accounts for each user in their main currency,
    using the exact same conversion helper and active exchange rates as all views.
    """
    User = get_user_model()
    users = User.objects.prefetch_related('main_currency__currency').filter(main_currency__isnull=False)
    exchange_rates = get_current_exchange_rates()
    totals = {}
    for user in users:
        mc_pk = user.main_currency.currency.pk
        balances = Account.objects.filter(
            owner=user, visible=True
        ).values('currency').annotate(total=Sum('current_balance'))
        totals[user] = convert_all(balances, mc_pk, exchange_rates)
    return totals

class UpdateExchangeRatesView(SuperuserRequiredMixin, View):
    """
    View for updating all foreign currency exchange rates relative to the Dollar (USD)
    for a given date, similarly to update_exchange_rate.py.
    Generates all directional pairs between currencies and optionally creates
    automatic balance reconciliation transactions for exchange rate differences.
    """
    template_name = 'partials/exchange_rate/update.html'

    def get(self, request, *args, **kwargs):
        currencies = Currency.objects.all().order_by('pk')
        usd = Currency.objects.filter(code='USD').first() or Currency.objects.get(pk=1)

        # Active rates vs USD
        active_rates = {}
        for c in currencies:
            if c == usd:
                active_rates[c.code] = Decimal('1.000000')
            else:
                er = ExchangeRate.objects.filter(currency1=c, currency2=usd, active=True).last()
                active_rates[c.code] = er.exchange_rate if er else Decimal('1.000000')

        context = {
            'currencies': currencies,
            'usd': usd,
            'active_rates': active_rates,
            'default_date': datetime.date.today().strftime('%Y-%m-%d'),
        }
        return render(request, self.template_name, context)

    def post(self, request, *args, **kwargs):
        target_date_str = request.POST.get('date') or datetime.date.today().strftime('%Y-%m-%d')
        try:
            target_date = datetime.datetime.strptime(target_date_str, '%Y-%m-%d').date()
        except ValueError:
            target_date = datetime.date.today()

        currencies = list(Currency.objects.all().order_by('pk'))
        usd = Currency.objects.filter(code='USD').first() or Currency.objects.get(pk=1)

        # Collect rates vs USD from the form
        rates_vs_usd = {}
        rates_vs_usd[usd.code] = Decimal('1.0')

        for c in currencies:
            if c.code == 'USD':
                continue
            val_str = request.POST.get(f'rate_{c.code}')
            if not val_str:
                messages.error(request, _("Please provide an exchange rate for %(code)s.") % {'code': c.code})
                return redirect('update_exchange_rates')
            try:
                val_clean = val_str.strip().replace(',', '.')
                rate_val = Decimal(val_clean)
                if rate_val <= 0:
                    raise ValueError()
                rates_vs_usd[c.code] = rate_val
            except Exception:
                messages.error(request, _("Invalid rate for %(code)s: '%(val)s'. Must be a positive number.") % {'code': c.code, 'val': val_str})
                return redirect('update_exchange_rates')

        reconcile = request.POST.get('reconcile') == 'on'

        # Calculate previous balances before updating rates
        previous_balances = calculate_all_users_balances() if reconcile else {}

        with transaction.atomic():
            pairs_count = 0
            for c1 in currencies:
                for c2 in currencies:
                    if c1 == c2:
                        continue
                    rate = round(Decimal(rates_vs_usd[c1.code] / rates_vs_usd[c2.code]), 6)
                    ExchangeRate.objects.filter(currency1=c1, currency2=c2, active=True).update(active=False)
                    ExchangeRate.objects.create(
                        currency1=c1,
                        currency2=c2,
                        exchange_rate=rate,
                        date=target_date,
                        active=True
                    )
                    pairs_count += 1

            # Perform automatic balance reconciliation if enabled
            if reconcile:
                new_balances = calculate_all_users_balances()
                for user, prev_balance in previous_balances.items():
                    new_balance = new_balances.get(user, prev_balance)
                    diff = round(Decimal(new_balance - prev_balance), 2)
                    if diff != 0:
                        Transaction.objects.create(
                            user=user,
                            amount=abs(diff),
                            description='Automatic Reconciliation of Exchange Rates Values',
                            from_account=None,
                            transaction_type='+' if diff > 0 else '-',
                            date=datetime.datetime.combine(target_date, datetime.datetime.now().time()),
                        )

        messages.success(request, _("Successfully updated exchange rates for %(count)s currencies (%(pairs)s pairs) on %(date)s.") % {
            'count': len(currencies),
            'pairs': pairs_count,
            'date': target_date,
        })
        return redirect('exchange_rate_list')

@login_required
def fetch_bcv_rates(request):
    """
    API endpoint to fetch live official exchange rates from BCV (superuser only).
    Returns JSON with scraped values and computed rates vs the dollar.
    """
    if not request.user.is_superuser:
        return HttpResponseForbidden(_("Only superusers can fetch or update global exchange rates."))
    res = scrape_bcv_rates()
    if not res or not res.get('success'):
        return JsonResponse({'success': False, 'error': res.get('error') if res else _('Could not connect to BCV website.')})

    dolar = res.get('dolar')
    if not dolar or dolar <= 0:
        return JsonResponse({'success': False, 'error': _('Invalid dollar rate returned by BCV.')})

    rates_vs_usd = {
        'VES': dolar,
        'EUR': round(dolar / res['euro'], 6) if res.get('euro') else None,
        'CNY': round(dolar / res['yuan'], 6) if res.get('yuan') else None,
        'TRY': round(dolar / res['lira'], 6) if res.get('lira') else None,
        'RUB': round(dolar / res['rublo'], 6) if res.get('rublo') else None,
    }

    return JsonResponse({
        'success': True,
        'date': res.get('date'),
        'bcv_values': {
            'dolar': res.get('dolar'),
            'euro': res.get('euro'),
            'yuan': res.get('yuan'),
            'lira': res.get('lira'),
            'rublo': res.get('rublo'),
        },
        'rates_vs_usd': rates_vs_usd,
    })


class _CashFlowReportHelpers:
    """Shared conversion, statistics, and deviation classification helpers for cash flow reports."""

    def _build_tx_converter(self, transactions, main_currency_pk):
        """Returns a callable converting a Transaction instance to unrounded Decimal in main_currency."""
        er_ids = [tx.exchange_rate_id for tx in transactions if tx.exchange_rate_id]
        er_map = {
            row['id']: row
            for row in ExchangeRate.objects.filter(id__in=er_ids).values('id', 'exchange_rate', 'currency1', 'currency2')
        } if er_ids else {}
        fallback_cache = {}

        def to_mc(tx):
            amount = Decimal(tx.amount or 0)
            if amount == 0:
                return Decimal('0')
            tx_currency = tx.from_account.currency_id if tx.from_account_id else main_currency_pk
            if tx_currency == main_currency_pk:
                return amount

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

            return (amount / rate) if rate else amount

        return to_mc

    def _calc_stats(self, values):
        """Computes mean and population std dev over Decimal values."""
        n = len(values)
        if n == 0:
            return Decimal('0.00'), Decimal('0.00')
        mean = sum(values, Decimal('0')) / Decimal(n)
        if n < 2:
            return round(mean, 2), Decimal('0.00')
        variance = sum((v - mean) ** 2 for v in values) / Decimal(n)
        std_dev = variance.sqrt() if variance > 0 else Decimal('0')
        return round(mean, 2), round(std_dev, 2)

    def _calc_median(self, values):
        """Computes median over Decimal values."""
        if not values:
            return Decimal('0.00')
        s = sorted(values)
        mid = len(s) // 2
        if len(s) % 2 == 1:
            return round(s[mid], 2)
        return round((s[mid - 1] + s[mid]) / Decimal('2'), 2)

    def _prev_month_tuple(self, year, month, steps=1):
        y, m = year, month
        for _ in range(steps):
            if m == 1:
                m = 12
                y -= 1
            else:
                m -= 1
        return y, m


class TagCashFlowReportView(LoginRequiredMixin, _CashFlowReportHelpers, View):
    """
    Interactive cash flow report by declared tag for a given month or year.
    - Separates Income (+) and Expense (-) transactions per tag using historical exchange rates.
    - Computes net cash flow per tag (and 12-month breakdown in yearly mode).
    - Detects relative deviations (vs monthly goal, prior active 3-month baseline, or yearly mean / z-score).
    - Supports CSV export (?format=csv) and rich Chart.js visualizations.
    """
    template_name = 'partials/tags/report.html'
    MONTH_NAMES = [
        (1, _l('January'), _l('Jan')), (2, _l('February'), _l('Feb')), (3, _l('March'), _l('Mar')),
        (4, _l('April'), _l('Apr')), (5, _l('May'), _l('May')), (6, _l('June'), _l('Jun')),
        (7, _l('July'), _l('Jul')), (8, _l('August'), _l('Aug')), (9, _l('September'), _l('Sep')),
        (10, _l('October'), _l('Oct')), (11, _l('November'), _l('Nov')), (12, _l('December'), _l('Dec')),
    ]

    def _classify_deviation(self, pct, z_score=None, over_goal=False):
        """Classifies relative deviation severity and returns badge metadata."""
        if (z_score is not None and z_score >= Decimal('1.5')) or (pct is not None and pct >= Decimal('50')):
            return ('high', _('High Alert'), 'badge-error')
        if (pct is not None and pct >= Decimal('25')) or over_goal:
            return ('moderate', _('Moderate'), 'badge-warning')
        if pct is not None and pct <= Decimal('-25'):
            return ('favorable', _('Below Avg.'), 'badge-success')
        return ('normal', _('Stable'), 'badge-ghost')

    def get(self, request, *args, **kwargs):
        import csv

        today = datetime.date.today()
        main_currency = request.user.main_currency.currency
        main_currency_pk = main_currency.pk

        mode = request.GET.get('mode', 'month')
        if mode not in ('month', 'year'):
            mode = 'month'

        try:
            year = int(request.GET.get('year') or today.year)
        except ValueError:
            year = today.year

        try:
            month = int(request.GET.get('month') or today.month)
            if not (1 <= month <= 12):
                month = today.month
        except ValueError:
            month = today.month

        selected_tag_id = request.GET.get('tag') or ''
        tx_type_filter = request.GET.get('type', 'all')
        if tx_type_filter not in ('all', '+', '-'):
            tx_type_filter = 'all'
        include_internal = request.GET.get('include_internal') == 'on'

        all_user_tags = list(Tag.objects.filter(user=request.user).order_by('name'))
        tags_to_report = [t for t in all_user_tags if str(t.pk) == selected_tag_id] if selected_tag_id else all_user_tags

        # Available years from user's tagged transactions + joined year + current year
        tx_years = {
            d.year for d in Transaction.objects.filter(
                Q(from_account__owner=request.user) | Q(user=request.user),
                tag__isnull=False
            ).values_list('date', flat=True)
        }
        tx_years.add(today.year)
        tx_years.add(year)
        if request.user.date_joined:
            tx_years.add(request.user.date_joined.year)
        available_years = sorted(tx_years, reverse=True)

        # Base queryset for the selected period
        tx_qs = Transaction.objects.select_related(
            'from_account', 'from_account__currency', 'tag', 'exchange_rate'
        ).filter(
            Q(from_account__owner=request.user) | Q(user=request.user),
            tag__in=tags_to_report,
            date__year=year,
            hold=False,
            opening=False,
        ).exclude(from_account__visible=False)

        if not include_internal:
            tx_qs = tx_qs.filter(internal=False)
        if mode == 'month':
            tx_qs = tx_qs.filter(date__month=month)

        tx_list = list(tx_qs.order_by('date', 'id'))

        # Baseline transactions for monthly mode (previous 3 months for relative deviation)
        baseline_txs = []
        prev_periods = []
        if mode == 'month':
            prev_periods = [self._prev_month_tuple(year, month, i) for i in (1, 2, 3)]
            q_prev = Q()
            for py, pm in prev_periods:
                q_prev |= Q(date__year=py, date__month=pm)
            base_qs = Transaction.objects.select_related(
                'from_account', 'from_account__currency', 'tag', 'exchange_rate'
            ).filter(
                Q(from_account__owner=request.user) | Q(user=request.user),
                tag__in=tags_to_report,
                hold=False,
                opening=False,
            ).filter(q_prev).exclude(from_account__visible=False)
            if not include_internal:
                base_qs = base_qs.filter(internal=False)
            baseline_txs = list(base_qs)

        # Single batched converter covering both current and baseline transactions
        to_mc = self._build_tx_converter(tx_list + baseline_txs, main_currency_pk)

        # Group current transactions by tag
        txs_by_tag = {t.pk: [] for t in tags_to_report}
        for tx in tx_list:
            if tx.tag_id in txs_by_tag:
                txs_by_tag[tx.tag_id].append(tx)

        # Group baseline expenses by tag and (year, month)
        baseline_expense_by_tag = {t.pk: {p: Decimal('0') for p in prev_periods} for t in tags_to_report}
        for tx in baseline_txs:
            if tx.transaction_type == '-' and tx.tag_id in baseline_expense_by_tag:
                key = (tx.date.year, tx.date.month)
                if key in baseline_expense_by_tag[tx.tag_id]:
                    baseline_expense_by_tag[tx.tag_id][key] += to_mc(tx)

        # Handle CSV export
        if request.GET.get('format') == 'csv':
            response = HttpResponse(content_type='text/csv; charset=utf-8')
            period_label = f"{year}-{month:02d}" if mode == 'month' else f"{year}"
            response['Content-Disposition'] = f'attachment; filename="tag_report_{period_label}.csv"'
            response.write('\ufeff')
            writer = csv.writer(response)
            writer.writerow([
                _('Tag'), _('Date'), _('Account'), _('Description'), _('Type'),
                _('Internal'), _('Original Currency'), _('Original Amount'),
                _('Amount (%(code)s)') % {'code': main_currency.code}, _('Reference')
            ])
            for tag in tags_to_report:
                for tx in txs_by_tag[tag.pk]:
                    if tx_type_filter != 'all' and tx.transaction_type != tx_type_filter:
                        continue
                    mc_val = round(to_mc(tx), 2)
                    signed_mc = mc_val if tx.transaction_type == '+' else -mc_val
                    writer.writerow([
                        tag.name,
                        tx.date.strftime('%Y-%m-%d %H:%M'),
                        tx.from_account.name if tx.from_account else '-',
                        tx.description or '',
                        _('Income') if tx.transaction_type == '+' else _('Expense'),
                        _('Yes') if tx.internal else _('No'),
                        tx.from_account.currency.code if tx.from_account else main_currency.code,
                        f"{tx.amount:.2f}",
                        f"{signed_mc:.2f}",
                        tx.reference or '',
                    ])
            return response

        # Build structured tag reports
        tag_reports = []
        deviations = []
        grand_income = Decimal('0')
        grand_expense = Decimal('0')
        total_tx_count = 0

        global_monthly = {
            m: {'month': m, 'name': name, 'short': short, 'income': Decimal('0'), 'expense': Decimal('0'), 'count': 0}
            for m, name, short in self.MONTH_NAMES
        }

        for tag in tags_to_report:
            tag_txs = txs_by_tag[tag.pk]
            income_txs = []
            expense_txs = []
            sum_in = Decimal('0')
            sum_out = Decimal('0')

            monthly_buckets = {
                m: {'month': m, 'name': name, 'short': short, 'income': Decimal('0'), 'expense': Decimal('0'), 'count': 0, 'in_count': 0, 'out_count': 0}
                for m, name, short in self.MONTH_NAMES
            }

            for tx in tag_txs:
                mc_raw = to_mc(tx)
                mc_rounded = round(mc_raw, 2)
                tx_entry = {
                    'tx': tx,
                    'mc_amount': mc_rounded,
                    'month': tx.date.month,
                }
                mb = monthly_buckets[tx.date.month]
                gb = global_monthly[tx.date.month]

                if tx.transaction_type == '+':
                    income_txs.append(tx_entry)
                    sum_in += mc_raw
                    mb['income'] += mc_raw
                    mb['in_count'] += 1
                    gb['income'] += mc_raw
                else:
                    expense_txs.append(tx_entry)
                    sum_out += mc_raw
                    mb['expense'] += mc_raw
                    mb['out_count'] += 1
                    gb['expense'] += mc_raw

                mb['count'] += 1
                gb['count'] += 1

            total_in = round(sum_in, 2)
            total_out = round(sum_out, 2)
            net_flow = round(sum_in - sum_out, 2)
            grand_income += sum_in
            grand_expense += sum_out
            tx_count = len(income_txs) + len(expense_txs)
            total_tx_count += tx_count

            # Relative deviation calculation
            goal = Decimal(tag.month_goal or 0)
            goal_dev_pct = None
            over_goal = False
            if mode == 'month' and goal > 0:
                goal_dev_pct = round(((total_out - goal) / goal) * Decimal('100'), 1)
                over_goal = total_out > goal

            deviation_pct = None
            baseline_avg = Decimal('0.00')
            z_score = None
            monthly_breakdown = []
            tag_anomalies = []

            if mode == 'month':
                active_prev = [v for v in baseline_expense_by_tag[tag.pk].values() if v > 0]
                if active_prev:
                    baseline_avg, base_std = self._calc_stats(active_prev)
                    if baseline_avg > 0:
                        deviation_pct = round(((total_out - baseline_avg) / baseline_avg) * Decimal('100'), 1)
                    if base_std > 0:
                        z_score = round((total_out - baseline_avg) / base_std, 2)

                level, label, badge_class = self._classify_deviation(
                    deviation_pct if deviation_pct is not None else goal_dev_pct,
                    z_score=z_score,
                    over_goal=over_goal,
                )

                if level in ('high', 'moderate') and total_out > 0:
                    deviations.append({
                        'tag': tag,
                        'period': f"{self.MONTH_NAMES[month - 1][1]} {year}",
                        'spent': total_out,
                        'baseline': baseline_avg if baseline_avg > 0 else goal,
                        'baseline_label': _('3-month avg.') if baseline_avg > 0 else _('Monthly goal'),
                        'pct': deviation_pct if deviation_pct is not None else goal_dev_pct,
                        'z_score': z_score,
                        'level': level,
                        'label': label,
                        'badge_class': badge_class,
                    })
            else:
                # Yearly mode: evaluate active months against yearly mean & std dev
                active_month_outs = [monthly_buckets[m]['expense'] for m in range(1, 13) if monthly_buckets[m]['expense'] > 0]
                baseline_avg, year_std = self._calc_stats(active_month_outs)
                max_dev_pct = None
                max_z = None

                for m in range(1, 13):
                    mb = monthly_buckets[m]
                    m_in = round(mb['income'], 2)
                    m_out = round(mb['expense'], 2)
                    m_net = round(mb['income'] - mb['expense'], 2)
                    m_pct = None
                    m_z = None
                    m_over_goal = goal > 0 and m_out > goal

                    if baseline_avg > 0 and m_out > 0:
                        m_pct = round(((m_out - baseline_avg) / baseline_avg) * Decimal('100'), 1)
                    if year_std > 0 and m_out > 0:
                        m_z = round((m_out - baseline_avg) / year_std, 2)

                    m_level, m_label, m_badge = self._classify_deviation(m_pct, z_score=m_z, over_goal=m_over_goal) if m_out > 0 else ('normal', '-', 'badge-ghost')

                    if m_pct is not None and (max_dev_pct is None or m_pct > max_dev_pct):
                        max_dev_pct = m_pct
                    if m_z is not None and (max_z is None or m_z > max_z):
                        max_z = m_z

                    if m_level in ('high', 'moderate') and m_out > 0:
                        anom = {
                            'tag': tag,
                            'period': f"{mb['name']} {year}",
                            'month': m,
                            'spent': m_out,
                            'baseline': baseline_avg if baseline_avg > 0 else goal,
                            'baseline_label': _('Yearly monthly avg.') if baseline_avg > 0 else _('Monthly goal'),
                            'pct': m_pct if m_pct is not None else (round(((m_out - goal) / goal) * Decimal('100'), 1) if goal > 0 else None),
                            'z_score': m_z,
                            'level': m_level,
                            'label': m_label,
                            'badge_class': m_badge,
                        }
                        tag_anomalies.append(anom)
                        deviations.append(anom)

                    monthly_breakdown.append({
                        'month': m,
                        'name': mb['name'],
                        'short': mb['short'],
                        'income': m_in,
                        'expense': m_out,
                        'net_flow': m_net,
                        'count': mb['count'],
                        'in_count': mb['in_count'],
                        'out_count': mb['out_count'],
                        'dev_pct': m_pct,
                        'z_score': m_z,
                        'level': m_level,
                        'label': m_label,
                        'badge_class': m_badge,
                    })

                deviation_pct = max_dev_pct
                z_score = max_z
                level = 'high' if any(a['level'] == 'high' for a in tag_anomalies) else ('moderate' if tag_anomalies else 'normal')
                label = _('Spiky') if level == 'high' else (_('Moderate') if level == 'moderate' else _('Stable'))
                badge_class = 'badge-error' if level == 'high' else ('badge-warning' if level == 'moderate' else 'badge-ghost')

            if tx_type_filter == '+':
                visible_in, visible_out = income_txs, []
            elif tx_type_filter == '-':
                visible_in, visible_out = [], expense_txs
            else:
                visible_in, visible_out = income_txs, expense_txs

            tag_reports.append({
                'tag': tag,
                'income_txs': visible_in,
                'expense_txs': visible_out,
                'total_in': total_in,
                'total_out': total_out,
                'net_flow': net_flow,
                'tx_count': tx_count,
                'goal': round(goal, 2),
                'goal_dev_pct': goal_dev_pct,
                'over_goal': over_goal,
                'baseline_avg': baseline_avg,
                'deviation_pct': deviation_pct,
                'z_score': z_score,
                'dev_level': level,
                'dev_label': label,
                'dev_badge_class': badge_class,
                'monthly_breakdown': monthly_breakdown,
                'anomalies': tag_anomalies,
            })

        # Sort tags with activity first (by total volume descending)
        tag_reports.sort(key=lambda r: (r['tx_count'] > 0, r['total_out'] + r['total_in'], r['tag'].name.lower()), reverse=True)
        # Sort deviations by severity then % descending
        deviations.sort(key=lambda d: (d['level'] == 'high', float(d['pct'] or 0)), reverse=True)

        # Global monthly summary (for yearly mode)
        global_monthly_summary = []
        active_global_outs = [global_monthly[m]['expense'] for m in range(1, 13) if global_monthly[m]['expense'] > 0]
        global_out_mean, global_out_std = self._calc_stats(active_global_outs)
        for m in range(1, 13):
            gb = global_monthly[m]
            g_in = round(gb['income'], 2)
            g_out = round(gb['expense'], 2)
            g_net = round(gb['income'] - gb['expense'], 2)
            g_pct = round(((g_out - global_out_mean) / global_out_mean) * Decimal('100'), 1) if (global_out_mean > 0 and g_out > 0) else None
            g_z = round((g_out - global_out_mean) / global_out_std, 2) if (global_out_std > 0 and g_out > 0) else None
            g_level, g_label, g_badge = self._classify_deviation(g_pct, z_score=g_z) if g_out > 0 else ('normal', '-', 'badge-ghost')
            global_monthly_summary.append({
                'month': m,
                'name': gb['name'],
                'short': gb['short'],
                'income': g_in,
                'expense': g_out,
                'net_flow': g_net,
                'count': gb['count'],
                'dev_pct': g_pct,
                'z_score': g_z,
                'level': g_level,
                'label': g_label,
                'badge_class': g_badge,
            })

        grand_in_r = round(grand_income, 2)
        grand_out_r = round(grand_expense, 2)
        grand_net_r = round(grand_income - grand_expense, 2)
        active_tags_count = sum(1 for r in tag_reports if r['tx_count'] > 0)

        # Chart.js JSON payload (safe via Django's json_script filter)
        active_reports = [r for r in tag_reports if r['tx_count'] > 0]
        chart_data = {
            'mode': mode,
            'currency': main_currency.code,
            'tag_labels': [r['tag'].name for r in active_reports],
            'tag_incomes': [float(r['total_in']) for r in active_reports],
            'tag_expenses': [float(r['total_out']) for r in active_reports],
            'tag_net_flows': [float(r['net_flow']) for r in active_reports],
            'tag_deviations': [float(r['deviation_pct']) if r['deviation_pct'] is not None else 0.0 for r in active_reports],
            'month_labels': [str(m['short']) for m in global_monthly_summary],
            'month_incomes': [float(m['income']) for m in global_monthly_summary],
            'month_expenses': [float(m['expense']) for m in global_monthly_summary],
            'month_net_flows': [float(m['net_flow']) for m in global_monthly_summary],
            'month_avg_expense': float(global_out_mean),
            'month_dev_pcts': [float(m['dev_pct']) if m['dev_pct'] is not None else 0.0 for m in global_monthly_summary],
        }

        # Build historical external expense averages & financial health KPIs (read-only)
        all_ext_exp_qs = Transaction.objects.select_related(
            'from_account', 'from_account__currency', 'tag', 'exchange_rate'
        ).filter(
            Q(from_account__owner=request.user) | Q(user=request.user),
            transaction_type='-',
            hold=False,
            internal=False,
            opening=False,
        ).exclude(from_account__visible=False)
        all_ext_exp_list = list(all_ext_exp_qs)
        to_mc_hist = self._build_tx_converter(all_ext_exp_list, main_currency_pk)

        # Current active balances & assigned per tag (for Runway / coverage in months)
        active_ers = get_current_exchange_rates()
        total_visible_balance = convert_all(
            Account.objects.filter(owner=request.user, visible=True).values('currency').annotate(total=Sum('current_balance')),
            main_currency_pk,
            active_ers,
        )
        assigned_by_tag_raw = {}
        for mt in MoneyTag.objects.filter(
            account__owner=request.user, account__visible=True, tag__user=request.user
        ).values('tag_id', currency=F('account__currency')).annotate(total=Sum('amount')):
            assigned_by_tag_raw.setdefault(str(mt['tag_id']), []).append({
                'currency': mt['currency'],
                'total': mt['total'],
            })
        assigned_by_tag_mc = {
            tk: convert_all(items, main_currency_pk, active_ers)
            for tk, items in assigned_by_tag_raw.items()
        }

        def _median(vals):
            if not vals:
                return Decimal('0.00')
            s = sorted(vals)
            mid = len(s) // 2
            if len(s) % 2 == 1:
                return round(s[mid], 2)
            return round((s[mid - 1] + s[mid]) / Decimal('2'), 2)

        def _stability(cv, n_months):
            if n_months < 2 or cv is None:
                return (_('One-off'), 'badge-ghost')
            if cv < Decimal('20'):
                return (_('Fixed'), 'badge-success')
            if cv <= Decimal('50'):
                return (_('Variable'), 'badge-warning')
            return (_('Volatile'), 'badge-error')

        ext_global_months = {}
        ext_global_total = Decimal('0')
        ext_global_count = 0
        ext_untagged_total = Decimal('0')
        ext_untagged_count = 0
        ext_friction_total = Decimal('0')
        ext_by_tag = {}
        friction_keywords = ('comisi', 'pérdida', 'perdida', 'impuesto', 'arancel')

        for tx in all_ext_exp_list:
            val = to_mc_hist(tx)
            ym = (tx.date.year, tx.date.month)
            ext_global_months[ym] = ext_global_months.get(ym, Decimal('0')) + val
            ext_global_total += val
            ext_global_count += 1
            if tx.tag_id:
                tkey = str(tx.tag_id)
                tname = tx.tag.name
                tlow = tname.lower()
                if any(k in tlow for k in friction_keywords):
                    ext_friction_total += val
            else:
                tkey = '__none__'
                tname = _('(Untagged)')
                ext_untagged_total += val
                ext_untagged_count += 1
            entry = ext_by_tag.setdefault(tkey, {'name': tname, 'total': Decimal('0'), 'count': 0, 'months': {}})
            entry['total'] += val
            entry['count'] += 1
            entry['months'][ym] = entry['months'].get(ym, Decimal('0')) + val

        ext_n_months = len(ext_global_months)
        ext_global_month_vals = list(ext_global_months.values())
        ext_overall_mean, ext_overall_std = self._calc_stats(ext_global_month_vals)
        ext_overall_avg_month = round(ext_global_total / Decimal(ext_n_months), 2) if ext_n_months else Decimal('0.00')
        ext_overall_avg_tx = round(ext_global_total / Decimal(ext_global_count), 2) if ext_global_count else Decimal('0.00')
        ext_overall_median = _median(ext_global_month_vals)
        ext_overall_cv = round((ext_overall_std / ext_overall_mean) * Decimal('100'), 1) if (ext_n_months >= 2 and ext_overall_mean > 0) else None
        ext_overall_stab_label, ext_overall_stab_badge = _stability(ext_overall_cv, ext_n_months)
        ext_overall_runway = round(total_visible_balance / ext_overall_avg_month, 1) if ext_overall_avg_month > 0 else None

        # Financial health KPIs (use ALL external period income/expense when viewing all tags for accurate savings rate)
        if not selected_tag_id:
            period_ext_qs = Transaction.objects.select_related(
                'from_account', 'from_account__currency', 'exchange_rate'
            ).filter(
                Q(from_account__owner=request.user) | Q(user=request.user),
                date__year=year,
                hold=False,
                internal=False,
                opening=False,
            ).exclude(from_account__visible=False)
            if mode == 'month':
                period_ext_qs = period_ext_qs.filter(date__month=month)
            period_ext_list = list(period_ext_qs)
            to_mc_period = self._build_tx_converter(period_ext_list, main_currency_pk)
            period_in_all = sum((to_mc_period(t) for t in period_ext_list if t.transaction_type == '+'), Decimal('0'))
            period_out_all = sum((to_mc_period(t) for t in period_ext_list if t.transaction_type == '-'), Decimal('0'))
            savings_rate = round(((period_in_all - period_out_all) / period_in_all) * Decimal('100'), 1) if period_in_all > 0 else None
        else:
            savings_rate = round(((grand_income - grand_expense) / grand_income) * Decimal('100'), 1) if grand_income > 0 else None
        friction_pct = round((ext_friction_total / ext_global_total) * Decimal('100'), 1) if ext_global_total > 0 else Decimal('0.0')
        untagged_pct = round((ext_untagged_total / ext_global_total) * Decimal('100'), 1) if ext_global_total > 0 else Decimal('0.0')
        tagging_completeness = round(Decimal('100') - untagged_pct, 1) if ext_global_total > 0 else Decimal('100.0')

        # Burn rate projection if viewing the current month
        burn_rate_projection = None
        if mode == 'month' and year == today.year and month == today.month and grand_expense > 0:
            days_in_month = calendar.monthrange(year, month)[1]
            elapsed = max(today.day, 1)
            burn_rate_projection = round((grand_expense / Decimal(elapsed)) * Decimal(days_in_month), 2)

        ext_tag_averages = []
        allowed_tag_keys = {str(t.pk) for t in tags_to_report}
        if not selected_tag_id:
            allowed_tag_keys.add('__none__')
        for tkey, entry in ext_by_tag.items():
            if tkey not in allowed_tag_keys:
                continue
            m_vals = list(entry['months'].values())
            m_act = len(m_vals)
            t_mean, t_std = self._calc_stats(m_vals)
            t_med = _median(m_vals)
            t_min = round(min(m_vals), 2) if m_vals else Decimal('0.00')
            t_max = round(max(m_vals), 2) if m_vals else Decimal('0.00')
            t_cv = round((t_std / t_mean) * Decimal('100'), 1) if (m_act >= 2 and t_mean > 0) else None
            stab_label, stab_badge = _stability(t_cv, m_act)
            share_pct = round((entry['total'] / ext_global_total) * Decimal('100'), 1) if ext_global_total > 0 else Decimal('0.0')
            avg_act = round(entry['total'] / Decimal(m_act), 2) if m_act else Decimal('0.00')
            assigned_mc = assigned_by_tag_mc.get(tkey, Decimal('0.00')) if tkey != '__none__' else None
            runway = round(assigned_mc / avg_act, 1) if (assigned_mc is not None and avg_act > 0) else None

            ext_tag_averages.append({
                'name': entry['name'],
                'total': round(entry['total'], 2),
                'share_pct': share_pct,
                'count': entry['count'],
                'active_months': m_act,
                'avg_per_active_month': avg_act,
                'avg_per_global_month': round(entry['total'] / Decimal(ext_n_months), 2) if ext_n_months else Decimal('0.00'),
                'median_month': t_med,
                'min_month': t_min,
                'max_month': t_max,
                'cv_pct': t_cv,
                'stability_label': stab_label,
                'stability_badge': stab_badge,
                'avg_per_tx': round(entry['total'] / Decimal(entry['count']), 2) if entry['count'] else Decimal('0.00'),
                'assigned_mc': assigned_mc,
                'runway_months': runway,
            })
        ext_tag_averages.sort(key=lambda r: r['avg_per_active_month'], reverse=True)

        context = {
            'mode': mode,
            'year': year,
            'month': month,
            'month_name': self.MONTH_NAMES[month - 1][1],
            'months': self.MONTH_NAMES,
            'available_years': available_years,
            'all_tags': all_user_tags,
            'selected_tag_id': selected_tag_id,
            'tx_type_filter': tx_type_filter,
            'include_internal': include_internal,
            'main_currency': main_currency,
            'tag_reports': tag_reports,
            'deviations': deviations,
            'global_monthly_summary': global_monthly_summary,
            'global_out_mean': global_out_mean,
            'grand_income': grand_in_r,
            'grand_expense': grand_out_r,
            'grand_net_flow': grand_net_r,
            'total_tx_count': total_tx_count,
            'active_tags_count': active_tags_count,
            'total_tags_count': len(tags_to_report),
            'total_visible_balance': total_visible_balance,
            'ext_global_total': round(ext_global_total, 2),
            'ext_global_count': ext_global_count,
            'ext_n_months': ext_n_months,
            'ext_overall_avg_month': ext_overall_avg_month,
            'ext_overall_avg_tx': ext_overall_avg_tx,
            'ext_overall_median': ext_overall_median,
            'ext_overall_cv': ext_overall_cv,
            'ext_overall_stab_label': ext_overall_stab_label,
            'ext_overall_stab_badge': ext_overall_stab_badge,
            'ext_overall_runway': ext_overall_runway,
            'ext_friction_total': round(ext_friction_total, 2),
            'friction_pct': friction_pct,
            'ext_untagged_total': round(ext_untagged_total, 2),
            'ext_untagged_count': ext_untagged_count,
            'untagged_pct': untagged_pct,
            'tagging_completeness': tagging_completeness,
            'savings_rate': savings_rate,
            'burn_rate_projection': burn_rate_projection,
            'ext_tag_averages': ext_tag_averages,
            'chart_data': chart_data,
        }
        return render(request, self.template_name, context)


class TagYearlyHistoryReportView(LoginRequiredMixin, _CashFlowReportHelpers, View):
    """
    Full-year historical report for each tag based on TagHistory (monthly assigned & spent snapshots),
    enriched with live external expense transaction totals when a month lacks a TagHistory snapshot.
    Supports interactive Chart.js visuals, 12-month matrices, CSV export, and multi-sheet XLSX export.
    """
    template_name = 'partials/tags/history_report.html'
    MONTH_NAMES = [
        (1, _l('January'), _l('Jan')), (2, _l('February'), _l('Feb')), (3, _l('March'), _l('Mar')),
        (4, _l('April'), _l('Apr')), (5, _l('May'), _l('May')), (6, _l('June'), _l('Jun')),
        (7, _l('July'), _l('Jul')), (8, _l('August'), _l('Aug')), (9, _l('September'), _l('Sep')),
        (10, _l('October'), _l('Oct')), (11, _l('November'), _l('Nov')), (12, _l('December'), _l('Dec')),
    ]

    def get(self, request, *args, **kwargs):
        import csv
        from reports.xlsx_writer import SimpleXlsxBuilder

        today = datetime.date.today()
        main_currency_obj = getattr(request.user, 'main_currency', None)
        if not main_currency_obj:
            messages.warning(request, _("Please configure a main currency before viewing tag history."))
            return redirect('tag_list')

        main_currency = main_currency_obj.currency
        main_currency_pk = main_currency.pk

        try:
            year = int(request.GET.get('year') or today.year)
        except ValueError:
            year = today.year

        selected_tag_id = (request.GET.get('tag') or '').strip()
        metric = request.GET.get('metric', 'both')
        if metric not in ('both', 'assigned', 'spent'):
            metric = 'both'

        all_user_tags = list(Tag.objects.filter(user=request.user).order_by('name'))
        tags_by_id = {str(t.pk): t for t in all_user_tags}
        if selected_tag_id and selected_tag_id not in tags_by_id:
            selected_tag_id = ''

        tags_to_report = [tags_by_id[selected_tag_id]] if selected_tag_id else all_user_tags

        # Available years from TagHistory and Transactions
        th_years = set(TagHistory.objects.filter(tag__user=request.user).values_list('year', flat=True).distinct())
        tx_years = {
            d.year for d in Transaction.objects.filter(
                Q(from_account__owner=request.user) | Q(user=request.user),
                tag__isnull=False,
            ).dates('date', 'year')
        }
        available_years = sorted(th_years | tx_years | {today.year, year}, reverse=True)

        # Fetch all TagHistory rows for the selected year and tags
        th_qs = TagHistory.objects.filter(tag__in=tags_to_report, year=year).select_related('tag')
        th_map = {}  # (tag_id, month) -> TagHistory
        for th in th_qs:
            th_map[(th.tag_id, th.month)] = th

        # Compute live external non-hold spending per (tag, month) as fallback/enrichment
        live_txs = list(
            Transaction.objects.select_related('from_account', 'from_account__currency', 'exchange_rate')
            .filter(
                Q(from_account__owner=request.user) | Q(user=request.user),
                tag__in=tags_to_report,
                date__year=year,
                transaction_type='-',
                hold=False,
                internal=False,
                opening=False,
            ).exclude(from_account__visible=False)
        )
        to_mc = self._build_tx_converter(live_txs, main_currency_pk)
        live_spent_map = {}  # (tag_id, month) -> Decimal
        for tx in live_txs:
            key = (tx.tag_id, tx.date.month)
            live_spent_map[key] = live_spent_map.get(key, Decimal('0')) + to_mc(tx)

        # Build per-tag yearly history rows
        tag_rows = []
        month_totals_assigned = {m: Decimal('0') for m in range(1, 13)}
        month_totals_has_assigned = {m: False for m in range(1, 13)}
        month_totals_spent = {m: Decimal('0') for m in range(1, 13)}
        month_totals_has_spent = {m: False for m in range(1, 13)}
        recorded_snapshots = 0
        total_goal_monthly = Decimal('0')

        for tag in tags_to_report:
            goal = round(Decimal(tag.month_goal or 0), 2)
            total_goal_monthly += goal

            months_data = []
            assigned_vals = []
            spent_vals = []
            total_spent_year = Decimal('0')
            first_assigned = None
            latest_assigned = None
            latest_assigned_month = None
            prev_assigned = None
            months_over_goal = 0
            tag_snapshots = 0

            for m, m_name, m_short in self.MONTH_NAMES:
                th = th_map.get((tag.pk, m))
                has_snapshot = th is not None
                assigned = None
                spent = None
                spent_source = None  # 'history' or 'live'
                live_spent = round(live_spent_map[(tag.pk, m)], 2) if (tag.pk, m) in live_spent_map else None

                if th is not None:
                    tag_snapshots += 1
                    recorded_snapshots += 1
                    assigned = round(Decimal(th.amount or 0), 2)
                    spent = round(Decimal(th.spent or 0), 2)
                    spent_source = 'history'
                    month_totals_assigned[m] += assigned
                    month_totals_has_assigned[m] = True
                    month_totals_spent[m] += spent
                    month_totals_has_spent[m] = True
                elif live_spent is not None and live_spent > 0:
                    spent = live_spent
                    spent_source = 'live'
                    month_totals_spent[m] += spent
                    month_totals_has_spent[m] = True

                delta_assigned = None
                if assigned is not None:
                    assigned_vals.append(assigned)
                    if first_assigned is None:
                        first_assigned = assigned
                    latest_assigned = assigned
                    latest_assigned_month = m
                    if prev_assigned is not None:
                        delta_assigned = round(assigned - prev_assigned, 2)
                    prev_assigned = assigned

                over_goal = False
                if spent is not None:
                    if spent > 0:
                        spent_vals.append(spent)
                    total_spent_year += spent
                    if goal > 0 and spent > goal:
                        over_goal = True
                        months_over_goal += 1

                months_data.append({
                    'month': m,
                    'name': m_name,
                    'short': m_short,
                    'has_snapshot': has_snapshot,
                    'assigned': assigned,
                    'spent': spent,
                    'spent_source': spent_source,
                    'live_spent': live_spent,
                    'delta_assigned': delta_assigned,
                    'over_goal': over_goal,
                    'remaining': round(assigned - spent, 2) if (assigned is not None and spent is not None) else None,
                })

            avg_assigned = round(sum(assigned_vals, Decimal('0')) / Decimal(len(assigned_vals)), 2) if assigned_vals else None
            min_assigned = round(min(assigned_vals), 2) if assigned_vals else None
            max_assigned = round(max(assigned_vals), 2) if assigned_vals else None
            delta_year = round(latest_assigned - first_assigned, 2) if (first_assigned is not None and latest_assigned is not None) else None

            total_spent_year = round(total_spent_year, 2)
            active_spent_months = len(spent_vals)
            avg_spent = round(total_spent_year / Decimal(active_spent_months), 2) if active_spent_months else Decimal('0.00')
            max_spent = round(max(spent_vals), 2) if spent_vals else Decimal('0.00')
            vs_goal_pct = round(((avg_spent - goal) / goal) * Decimal('100'), 1) if (goal > 0 and avg_spent > 0) else None

            tag_rows.append({
                'tag': tag,
                'goal': goal,
                'months': months_data,
                'snapshots': tag_snapshots,
                'has_any_data': (tag_snapshots > 0 or total_spent_year > 0),
                'avg_assigned': avg_assigned,
                'min_assigned': min_assigned,
                'max_assigned': max_assigned,
                'first_assigned': first_assigned,
                'latest_assigned': latest_assigned,
                'latest_assigned_month': latest_assigned_month,
                'delta_year': delta_year,
                'total_spent': total_spent_year,
                'avg_spent': avg_spent,
                'max_spent': max_spent,
                'active_spent_months': active_spent_months,
                'months_over_goal': months_over_goal,
                'vs_goal_pct': vs_goal_pct,
            })

        # Sort tags with data first by max activity (latest assigned + total spent)
        tag_rows.sort(
            key=lambda r: (
                r['has_any_data'],
                float(r['latest_assigned'] or 0) + float(r['total_spent'] or 0),
                r['tag'].name.lower(),
            ),
            reverse=True,
        )

        # Monthly aggregate summary
        months_summary = []
        peak_assigned_val = None
        peak_assigned_month_name = '-'
        latest_total_assigned = None
        latest_total_assigned_month_name = '-'
        months_with_snapshots = 0
        total_spent_all = Decimal('0')

        for m, m_name, m_short in self.MONTH_NAMES:
            tot_a = round(month_totals_assigned[m], 2) if month_totals_has_assigned[m] else None
            tot_s = round(month_totals_spent[m], 2) if month_totals_has_spent[m] else None
            if tot_a is not None:
                months_with_snapshots += 1
                latest_total_assigned = tot_a
                latest_total_assigned_month_name = m_name
                if peak_assigned_val is None or tot_a > peak_assigned_val:
                    peak_assigned_val = tot_a
                    peak_assigned_month_name = m_name
            if tot_s is not None:
                total_spent_all += tot_s
            months_summary.append({
                'month': m,
                'name': m_name,
                'short': m_short,
                'assigned': tot_a,
                'spent': tot_s,
            })

        total_spent_all = round(total_spent_all, 2)
        goal_coverage_pct = round((latest_total_assigned / total_goal_monthly) * Decimal('100'), 1) if (latest_total_assigned is not None and total_goal_monthly > 0) else None

        # Handle CSV export
        fmt = (request.GET.get('format') or '').lower()
        if fmt == 'csv':
            response = HttpResponse(content_type='text/csv; charset=utf-8')
            response['Content-Disposition'] = f'attachment; filename="tag_yearly_history_{year}.csv"'
            response.write('\ufeff')
            writer = csv.writer(response)
            writer.writerow([
                _('Tag'), _('Year'), _('Month'), _('Assigned (%(code)s)') % {'code': main_currency.code},
                _('Spent (%(code)s)') % {'code': main_currency.code}, _('Monthly Goal'),
                _('MoM Assigned Δ'), _('Source'),
            ])
            for row in tag_rows:
                for md in row['months']:
                    src = _('History') if md['spent_source'] == 'history' else (_('Live Tx') if md['spent_source'] == 'live' else '-')
                    writer.writerow([
                        row['tag'].name,
                        year,
                        str(md['name']),
                        f"{md['assigned']:.2f}" if md['assigned'] is not None else '',
                        f"{md['spent']:.2f}" if md['spent'] is not None else '',
                        f"{row['goal']:.2f}",
                        f"{md['delta_assigned']:.2f}" if md['delta_assigned'] is not None else '',
                        src,
                    ])
            return response

        # Handle multi-sheet XLSX export
        if fmt == 'xlsx':
            wb = SimpleXlsxBuilder()
            short_labels = [str(s) for _, _, s in self.MONTH_NAMES]
            mc = main_currency.code

            # Sheet 1: Assigned Matrix
            a_headers = [_('Tag')] + short_labels + [_('Avg.'), _('Min'), _('Max'), _('Latest'), _('Δ Year')]
            a_rows = [
                {'height': 24, 'cells': [(_('Tag Yearly History — Assigned (%(y)s, %(mc)s)') % {'y': year, 'mc': mc}, 1, 'str')]},
                {'height': 18, 'cells': [(f"{_('Year')}: {year}  |  {_('Base currency')}: {mc}", 2, 'str')]},
                {'height': 6, 'cells': []},
                {'height': 22, 'cells': [(h, 3, 'str') for h in a_headers]},
            ]
            for idx, r in enumerate(tag_rows):
                alt = idx % 2 == 1
                st_t = 5 if alt else 4
                st_n = 7 if alt else 6
                cells = [(r['tag'].name, st_t, 'str')]
                for md in r['months']:
                    cells.append((float(md['assigned']) if md['assigned'] is not None else '', st_n if md['assigned'] is not None else st_t, 'num' if md['assigned'] is not None else 'str'))
                for val in (r['avg_assigned'], r['min_assigned'], r['max_assigned'], r['latest_assigned'], r['delta_year']):
                    cells.append((float(val) if val is not None else '', st_n if val is not None else st_t, 'num' if val is not None else 'str'))
                a_rows.append(cells)

            # Totals row
            tot_cells = [(_('TOTAL'), 12, 'str')]
            for ms in months_summary:
                tot_cells.append((float(ms['assigned']) if ms['assigned'] is not None else '', 13 if ms['assigned'] is not None else 12, 'num' if ms['assigned'] is not None else 'str'))
            tot_cells.extend([('', 12, 'str')] * 5)
            a_rows.append(tot_cells)
            wb.add_sheet(
                _('Assigned Matrix'),
                a_rows,
                col_widths=[24] + [11] * 12 + [12, 12, 12, 12, 12],
                freeze_row=4,
                merges=['A1:R1', 'A2:R2'],
            )

            # Sheet 2: Spent Matrix
            s_headers = [_('Tag')] + short_labels + [_('Total'), _('Avg. / Mo'), _('Max'), _('Goal')]
            s_rows = [
                {'height': 24, 'cells': [(_('Tag Yearly History — Spent (%(y)s, %(mc)s)') % {'y': year, 'mc': mc}, 1, 'str')]},
                {'height': 18, 'cells': [(_('Uses TagHistory.spent when available, otherwise live external expenses.'), 2, 'str')]},
                {'height': 6, 'cells': []},
                {'height': 22, 'cells': [(h, 3, 'str') for h in s_headers]},
            ]
            for idx, r in enumerate(tag_rows):
                alt = idx % 2 == 1
                st_t = 5 if alt else 4
                st_n = 7 if alt else 6
                cells = [(r['tag'].name, st_t, 'str')]
                for md in r['months']:
                    cells.append((float(md['spent']) if md['spent'] is not None else '', st_n if md['spent'] is not None else st_t, 'num' if md['spent'] is not None else 'str'))
                for val in (r['total_spent'], r['avg_spent'], r['max_spent'], r['goal']):
                    cells.append((float(val) if val is not None else '', st_n, 'num'))
                s_rows.append(cells)

            st_cells = [(_('TOTAL'), 12, 'str')]
            for ms in months_summary:
                st_cells.append((float(ms['spent']) if ms['spent'] is not None else '', 13 if ms['spent'] is not None else 12, 'num' if ms['spent'] is not None else 'str'))
            st_cells.extend([(float(total_spent_all), 13, 'num'), ('', 12, 'str'), ('', 12, 'str'), (float(total_goal_monthly), 13, 'num')])
            s_rows.append(st_cells)
            wb.add_sheet(
                _('Spent Matrix'),
                s_rows,
                col_widths=[24] + [11] * 12 + [13, 12, 12, 12],
                freeze_row=4,
                merges=['A1:Q1', 'A2:Q2'],
            )

            resp = HttpResponse(
                wb.to_bytes(),
                content_type='application/vnd.openxmlformats-officedocument.spreadsheetml.sheet',
            )
            resp['Content-Disposition'] = f'attachment; filename="tag_yearly_history_{year}.xlsx"'
            return resp

        # Chart.js payload (top 6 active tags for multi-line evolution, or just the selected tag)
        top_tags = [r for r in tag_rows if r['has_any_data']][:6]
        chart_data = {
            'currency': main_currency.code,
            'year': year,
            'single_tag': bool(selected_tag_id),
            'single_goal': float(total_goal_monthly) if selected_tag_id and total_goal_monthly > 0 else None,
            'month_labels': [str(s) for _, _, s in self.MONTH_NAMES],
            'total_assigned': [float(m['assigned']) if m['assigned'] is not None else None for m in months_summary],
            'total_spent': [float(m['spent']) if m['spent'] is not None else 0.0 for m in months_summary],
            'series_assigned': [
                {
                    'name': r['tag'].name,
                    'data': [float(md['assigned']) if md['assigned'] is not None else None for md in r['months']],
                }
                for r in top_tags
            ],
            'series_spent': [
                {
                    'name': r['tag'].name,
                    'data': [float(md['spent']) if md['spent'] is not None else 0.0 for md in r['months']],
                }
                for r in top_tags
            ],
        }

        context = {
            'year': year,
            'available_years': available_years,
            'all_tags': all_user_tags,
            'selected_tag_id': selected_tag_id,
            'metric': metric,
            'main_currency': main_currency,
            'months': self.MONTH_NAMES,
            'tag_rows': tag_rows,
            'months_summary': months_summary,
            'recorded_snapshots': recorded_snapshots,
            'months_with_snapshots': months_with_snapshots,
            'peak_assigned_val': peak_assigned_val,
            'peak_assigned_month_name': peak_assigned_month_name,
            'latest_total_assigned': latest_total_assigned,
            'latest_total_assigned_month_name': latest_total_assigned_month_name,
            'total_spent_all': total_spent_all,
            'total_goal_monthly': total_goal_monthly,
            'goal_coverage_pct': goal_coverage_pct,
            'chart_data': chart_data,
        }
        return render(request, self.template_name, context)


class AccountCashFlowReportView(LoginRequiredMixin, _CashFlowReportHelpers, View):
    """
    Interactive cash flow, deviation, and financial health indicators report
    grouped by Account / Transactions (covering all transactions, not only tagged ones).
    """
    template_name = 'partials/accounts/report.html'
    MONTH_NAMES = [
        (1, _l('January'), _l('Jan')), (2, _l('February'), _l('Feb')), (3, _l('March'), _l('Mar')),
        (4, _l('April'), _l('Apr')), (5, _l('May'), _l('May')), (6, _l('June'), _l('Jun')),
        (7, _l('July'), _l('Jul')), (8, _l('August'), _l('Aug')), (9, _l('September'), _l('Sep')),
        (10, _l('October'), _l('Oct')), (11, _l('November'), _l('Nov')), (12, _l('December'), _l('Dec')),
    ]

    def _classify_deviation(self, pct, z_score=None):
        if (z_score is not None and z_score >= Decimal('1.5')) or (pct is not None and pct >= Decimal('50')):
            return ('high', _('High Alert'), 'badge-error')
        if pct is not None and pct >= Decimal('25'):
            return ('moderate', _('Moderate'), 'badge-warning')
        if pct is not None and pct <= Decimal('-25'):
            return ('favorable', _('Below Avg.'), 'badge-success')
        return ('normal', _('Stable'), 'badge-ghost')

    def _stability(self, cv, n_months):
        if n_months < 2 or cv is None:
            return (_('One-off'), 'badge-ghost')
        if cv < Decimal('20'):
            return (_('Fixed'), 'badge-success')
        if cv <= Decimal('50'):
            return (_('Variable'), 'badge-warning')
        return (_('Volatile'), 'badge-error')

    def get(self, request, *args, **kwargs):
        import csv

        today = datetime.date.today()
        main_currency_obj = getattr(request.user, 'main_currency', None)
        if not main_currency_obj:
            messages.warning(request, _("Please configure a main currency before viewing account indicators."))
            return redirect('account_list')

        main_currency = main_currency_obj.currency
        main_currency_pk = main_currency.pk

        mode = request.GET.get('mode', 'month')
        if mode not in ('month', 'year'):
            mode = 'month'

        try:
            year = int(request.GET.get('year') or today.year)
        except ValueError:
            year = today.year

        try:
            month = int(request.GET.get('month') or today.month)
            if not (1 <= month <= 12):
                month = today.month
        except ValueError:
            month = today.month

        selected_account_id = request.GET.get('account') or ''
        tx_type_filter = request.GET.get('type', 'all')
        if tx_type_filter not in ('all', '+', '-'):
            tx_type_filter = 'all'
        include_internal = request.GET.get('include_internal') == 'on'

        all_user_accounts = list(
            Account.objects.filter(owner=request.user, visible=True)
            .select_related('currency')
            .order_by('name')
        )
        accounts_by_id = {str(a.pk): a for a in all_user_accounts}

        if selected_account_id and selected_account_id != '__none__' and selected_account_id not in accounts_by_id:
            selected_account_id = ''

        if selected_account_id == '__none__':
            accounts_to_report = []
            include_unassigned_bucket = True
        elif selected_account_id:
            accounts_to_report = [accounts_by_id[selected_account_id]]
            include_unassigned_bucket = False
        else:
            accounts_to_report = all_user_accounts
            include_unassigned_bucket = True

        # Available years from user's transactions
        year_dates = (
            Transaction.objects.filter(Q(from_account__owner=request.user) | Q(user=request.user))
            .dates('date', 'year', order='DESC')
        )
        available_years = sorted({d.year for d in year_dates} | {today.year, year}, reverse=True)

        # Base queryset for the selected period
        period_base_qs = Transaction.objects.select_related(
            'from_account', 'from_account__currency', 'tag', 'exchange_rate'
        ).filter(
            Q(from_account__owner=request.user) | Q(user=request.user),
            date__year=year,
            hold=False,
            opening=False,
        ).exclude(from_account__visible=False)
        if mode == 'month':
            period_base_qs = period_base_qs.filter(date__month=month)

        if selected_account_id == '__none__':
            period_base_qs = period_base_qs.filter(from_account__isnull=True)
        elif selected_account_id:
            period_base_qs = period_base_qs.filter(from_account_id=selected_account_id)

        all_period_txs = list(period_base_qs.order_by('-date', '-id'))
        tx_list = all_period_txs if include_internal else [t for t in all_period_txs if not t.internal]

        # Prior 3-month baseline (monthly mode)
        prev_periods = [self._prev_month_tuple(year, month, i) for i in (1, 2, 3)] if mode == 'month' else []
        baseline_txs = []
        if mode == 'month' and prev_periods:
            q_prev = Q()
            for py, pm in prev_periods:
                q_prev |= Q(date__year=py, date__month=pm)
            base_qs = Transaction.objects.select_related(
                'from_account', 'from_account__currency', 'exchange_rate'
            ).filter(
                Q(from_account__owner=request.user) | Q(user=request.user),
                hold=False,
                opening=False,
            ).filter(q_prev).exclude(from_account__visible=False)
            if not include_internal:
                base_qs = base_qs.filter(internal=False)
            if selected_account_id == '__none__':
                base_qs = base_qs.filter(from_account__isnull=True)
            elif selected_account_id:
                base_qs = base_qs.filter(from_account_id=selected_account_id)
            baseline_txs = list(base_qs)

        to_mc = self._build_tx_converter(all_period_txs + baseline_txs, main_currency_pk)

        # Period internal vs external volume ratio (shows transfer activity vs real cash flow)
        period_internal_vol = Decimal('0')
        period_internal_count = 0
        period_total_vol = Decimal('0')
        period_ext_in_all = Decimal('0')
        period_ext_out_all = Decimal('0')
        for tx in all_period_txs:
            val = to_mc(tx)
            period_total_vol += val
            if tx.internal:
                period_internal_vol += val
                period_internal_count += 1
            else:
                if tx.transaction_type == '+':
                    period_ext_in_all += val
                else:
                    period_ext_out_all += val
        internal_share_pct = round((period_internal_vol / period_total_vol) * Decimal('100'), 1) if period_total_vol > 0 else Decimal('0.0')

        # Active exchange rates for current balances
        active_ers = get_current_exchange_rates()
        account_balance_mc = {}
        total_visible_balance = Decimal('0')
        for a in all_user_accounts:
            bal_mc = convert_all([{'total': a.current_balance, 'currency': a.currency_id}], main_currency_pk, active_ers)
            account_balance_mc[str(a.pk)] = bal_mc
            total_visible_balance += bal_mc
        total_visible_balance = round(total_visible_balance, 2)

        # Group transactions by account key
        txs_by_acc = {str(a.pk): [] for a in accounts_to_report}
        if include_unassigned_bucket:
            has_unassigned = any(tx.from_account_id is None for tx in tx_list)
            if has_unassigned or selected_account_id == '__none__':
                txs_by_acc['__none__'] = []

        for tx in tx_list:
            key = str(tx.from_account_id) if tx.from_account_id else '__none__'
            if key in txs_by_acc:
                txs_by_acc[key].append(tx)

        # Baseline expenses by account and (year, month)
        baseline_exp_by_acc = {k: {p: Decimal('0') for p in prev_periods} for k in txs_by_acc}
        for tx in baseline_txs:
            if tx.transaction_type == '-':
                key = str(tx.from_account_id) if tx.from_account_id else '__none__'
                if key in baseline_exp_by_acc:
                    ym = (tx.date.year, tx.date.month)
                    if ym in baseline_exp_by_acc[key]:
                        baseline_exp_by_acc[key][ym] += to_mc(tx)

        # Handle CSV export
        if request.GET.get('format') == 'csv':
            response = HttpResponse(content_type='text/csv; charset=utf-8')
            period_label = f"{year}-{month:02d}" if mode == 'month' else f"{year}"
            response['Content-Disposition'] = f'attachment; filename="account_report_{period_label}.csv"'
            response.write('\ufeff')
            writer = csv.writer(response)
            writer.writerow([
                _('Account'), _('Date'), _('Tag'), _('Description'), _('Type'),
                _('Internal'), _('Original Currency'), _('Original Amount'),
                _('Amount (%(code)s)') % {'code': main_currency.code}, _('Reference')
            ])
            for key, acc_txs in txs_by_acc.items():
                acc_name = accounts_by_id[key].name if key in accounts_by_id else _('(No Account / Reconciliation)')
                for tx in acc_txs:
                    if tx_type_filter != 'all' and tx.transaction_type != tx_type_filter:
                        continue
                    mc_val = round(to_mc(tx), 2)
                    signed_mc = mc_val if tx.transaction_type == '+' else -mc_val
                    writer.writerow([
                        acc_name,
                        tx.date.strftime('%Y-%m-%d %H:%M'),
                        tx.tag.name if tx.tag else _('(Untagged)'),
                        tx.description or '',
                        _('Income') if tx.transaction_type == '+' else _('Expense'),
                        _('Yes') if tx.internal else _('No'),
                        tx.from_account.currency.code if tx.from_account else main_currency.code,
                        f"{tx.amount:.2f}",
                        f"{signed_mc:.2f}",
                        tx.reference or '',
                    ])
            return response

        # Build structured per-account reports
        account_reports = []
        deviations = []
        grand_income = Decimal('0')
        grand_expense = Decimal('0')
        total_tx_count = 0

        global_monthly = {
            m: {'month': m, 'name': name, 'short': short, 'income': Decimal('0'), 'expense': Decimal('0'), 'count': 0}
            for m, name, short in self.MONTH_NAMES
        }

        for key, acc_txs in txs_by_acc.items():
            acc_obj = accounts_by_id.get(key)
            acc_name = acc_obj.name if acc_obj else _('(No Account / Reconciliation)')
            acc_currency = acc_obj.currency.code if acc_obj else main_currency.code
            acc_native_bal = acc_obj.current_balance if acc_obj else None
            acc_mc_bal = account_balance_mc.get(key)

            income_txs = []
            expense_txs = []
            sum_in = Decimal('0')
            sum_out = Decimal('0')

            monthly_buckets = {
                m: {'month': m, 'name': name, 'short': short, 'income': Decimal('0'), 'expense': Decimal('0'), 'count': 0, 'in_count': 0, 'out_count': 0}
                for m, name, short in self.MONTH_NAMES
            }

            for tx in acc_txs:
                mc_raw = to_mc(tx)
                tx_entry = {
                    'tx': tx,
                    'mc_amount': round(mc_raw, 2),
                    'month': tx.date.month,
                }
                mb = monthly_buckets[tx.date.month]
                gb = global_monthly[tx.date.month]

                if tx.transaction_type == '+':
                    income_txs.append(tx_entry)
                    sum_in += mc_raw
                    mb['income'] += mc_raw
                    mb['in_count'] += 1
                    gb['income'] += mc_raw
                else:
                    expense_txs.append(tx_entry)
                    sum_out += mc_raw
                    mb['expense'] += mc_raw
                    mb['out_count'] += 1
                    gb['expense'] += mc_raw

                mb['count'] += 1
                gb['count'] += 1

            total_in = round(sum_in, 2)
            total_out = round(sum_out, 2)
            net_flow = round(sum_in - sum_out, 2)
            grand_income += sum_in
            grand_expense += sum_out
            tx_count = len(income_txs) + len(expense_txs)
            total_tx_count += tx_count

            baseline_avg = Decimal('0.00')
            deviation_pct = None
            z_score = None
            monthly_breakdown = []
            acc_anomalies = []

            if mode == 'month':
                active_prev = [v for v in baseline_exp_by_acc[key].values() if v > 0]
                if active_prev:
                    baseline_avg, base_std = self._calc_stats(active_prev)
                    if baseline_avg > 0:
                        deviation_pct = round(((total_out - baseline_avg) / baseline_avg) * Decimal('100'), 1)
                    if base_std > 0:
                        z_score = round((total_out - baseline_avg) / base_std, 2)

                level, label, badge_class = self._classify_deviation(deviation_pct, z_score=z_score)
                if level in ('high', 'moderate') and total_out > 0:
                    deviations.append({
                        'account_name': acc_name,
                        'currency': acc_currency,
                        'period': f"{self.MONTH_NAMES[month - 1][1]} {year}",
                        'spent': total_out,
                        'baseline': baseline_avg,
                        'baseline_label': _('3-month avg.'),
                        'pct': deviation_pct,
                        'z_score': z_score,
                        'level': level,
                        'label': label,
                        'badge_class': badge_class,
                    })
            else:
                active_month_outs = [monthly_buckets[m]['expense'] for m in range(1, 13) if monthly_buckets[m]['expense'] > 0]
                baseline_avg, year_std = self._calc_stats(active_month_outs)
                max_dev_pct = None
                max_z = None

                for m in range(1, 13):
                    mb = monthly_buckets[m]
                    m_in = round(mb['income'], 2)
                    m_out = round(mb['expense'], 2)
                    m_net = round(mb['income'] - mb['expense'], 2)
                    m_pct = round(((m_out - baseline_avg) / baseline_avg) * Decimal('100'), 1) if (baseline_avg > 0 and m_out > 0) else None
                    m_z = round((m_out - baseline_avg) / year_std, 2) if (year_std > 0 and m_out > 0) else None
                    m_level, m_label, m_badge = self._classify_deviation(m_pct, z_score=m_z) if m_out > 0 else ('normal', '-', 'badge-ghost')

                    if m_pct is not None and (max_dev_pct is None or m_pct > max_dev_pct):
                        max_dev_pct = m_pct
                    if m_z is not None and (max_z is None or m_z > max_z):
                        max_z = m_z

                    if m_level in ('high', 'moderate') and m_out > 0:
                        anom = {
                            'account_name': acc_name,
                            'currency': acc_currency,
                            'period': f"{mb['name']} {year}",
                            'month': m,
                            'spent': m_out,
                            'baseline': baseline_avg,
                            'baseline_label': _('Yearly monthly avg.'),
                            'pct': m_pct,
                            'z_score': m_z,
                            'level': m_level,
                            'label': m_label,
                            'badge_class': m_badge,
                        }
                        acc_anomalies.append(anom)
                        deviations.append(anom)

                    monthly_breakdown.append({
                        'month': m,
                        'name': mb['name'],
                        'short': mb['short'],
                        'income': m_in,
                        'expense': m_out,
                        'net_flow': m_net,
                        'count': mb['count'],
                        'dev_pct': m_pct,
                        'z_score': m_z,
                        'level': m_level,
                        'label': m_label,
                        'badge_class': m_badge,
                    })

                deviation_pct = max_dev_pct
                z_score = max_z
                level = 'high' if any(a['level'] == 'high' for a in acc_anomalies) else ('moderate' if acc_anomalies else 'normal')
                label = _('Spiky') if level == 'high' else (_('Moderate') if level == 'moderate' else _('Stable'))
                badge_class = 'badge-error' if level == 'high' else ('badge-warning' if level == 'moderate' else 'badge-ghost')

            if tx_type_filter == '+':
                visible_in, visible_out = income_txs, []
            elif tx_type_filter == '-':
                visible_in, visible_out = [], expense_txs
            else:
                visible_in, visible_out = income_txs, expense_txs

            account_reports.append({
                'key': key,
                'account': acc_obj,
                'name': acc_name,
                'currency': acc_currency,
                'native_balance': acc_native_bal,
                'balance_mc': acc_mc_bal,
                'income_txs': visible_in,
                'expense_txs': visible_out,
                'total_in': total_in,
                'total_out': total_out,
                'net_flow': net_flow,
                'tx_count': tx_count,
                'baseline_avg': baseline_avg,
                'deviation_pct': deviation_pct,
                'z_score': z_score,
                'dev_level': level,
                'dev_label': label,
                'dev_badge_class': badge_class,
                'monthly_breakdown': monthly_breakdown,
            })

        account_reports.sort(key=lambda r: (r['tx_count'] > 0, r['total_out'] + r['total_in'], r['name'].lower()), reverse=True)
        deviations.sort(key=lambda d: (d['level'] == 'high', float(d['pct'] or 0)), reverse=True)

        # Compute month-end closing balances for all 12 months of `year`
        # Walks backward from Account.current_balance using non-hold transactions
        # and converts with historical exchange rates as of each month-end.
        month_closing_balances = {}
        month_closing_by_account = {}
        closing_balance_start = None
        closing_balance_end = None
        closing_balance_change_pct = None
        closing_balance_change_abs = None
        has_closing_balance = bool(accounts_to_report)

        if has_closing_balance:
            year_start = datetime.datetime(year, 1, 1, 0, 0, 0)
            after_year_start_txs = list(
                Transaction.objects.filter(
                    from_account__in=accounts_to_report,
                    hold=False,
                    date__gt=year_start,
                ).values('from_account_id', 'transaction_type', 'amount', 'date')
            )
            # Also handle edge case of transactions exactly at start of next month+
            current_ym = (today.year, today.month)
            prev_closing_val = None

            for m in range(1, 13):
                if (year, m) > current_ym:
                    month_closing_balances[m] = {'balance_mc': None, 'delta_mc': None, 'delta_pct': None}
                    for a in accounts_to_report:
                        month_closing_by_account.setdefault(str(a.pk), {})[m] = {'native': None, 'mc': None}
                    continue

                last_day = calendar.monthrange(year, m)[1]
                cutoff_dt = datetime.datetime(year, m, last_day, 23, 59, 59, 999999)
                ers_asof = active_ers if (year, m) == current_ym else get_exchange_rates_as_of(datetime.date(year, m, last_day))

                deltas = {}
                for tx_row in after_year_start_txs:
                    if tx_row['date'] > cutoff_dt:
                        sign = Decimal('1') if tx_row['transaction_type'] == '+' else Decimal('-1')
                        deltas[tx_row['from_account_id']] = deltas.get(tx_row['from_account_id'], Decimal('0')) + sign * Decimal(tx_row['amount'])

                items_mc = []
                for a in accounts_to_report:
                    native_end = round(Decimal(a.current_balance) - deltas.get(a.pk, Decimal('0')), 2)
                    items_mc.append({'currency': a.currency_id, 'total': native_end})
                    acc_mc_end = convert_all([{'currency': a.currency_id, 'total': native_end}], main_currency_pk, ers_asof)
                    month_closing_by_account.setdefault(str(a.pk), {})[m] = {
                        'native': native_end,
                        'mc': round(acc_mc_end, 2),
                    }

                bal_mc = round(convert_all(items_mc, main_currency_pk, ers_asof), 2)
                delta_mc = None
                delta_pct = None
                if prev_closing_val is not None:
                    delta_mc = round(bal_mc - prev_closing_val, 2)
                    if prev_closing_val != 0:
                        delta_pct = round((delta_mc / abs(prev_closing_val)) * Decimal('100'), 1)

                month_closing_balances[m] = {
                    'balance_mc': bal_mc,
                    'delta_mc': delta_mc,
                    'delta_pct': delta_pct,
                }
                if closing_balance_start is None:
                    closing_balance_start = bal_mc
                closing_balance_end = bal_mc
                prev_closing_val = bal_mc

            if closing_balance_start is not None and closing_balance_end is not None:
                closing_balance_change_abs = round(closing_balance_end - closing_balance_start, 2)
                if closing_balance_start != 0:
                    closing_balance_change_pct = round((closing_balance_change_abs / abs(closing_balance_start)) * Decimal('100'), 1)

            # Attach per-account monthly closing balances to yearly breakdown rows
            for rep in account_reports:
                acc_cb_map = month_closing_by_account.get(rep['key'], {})
                for mb in rep['monthly_breakdown']:
                    cb_info = acc_cb_map.get(mb['month'], {'native': None, 'mc': None})
                    mb['closing_native'] = cb_info['native']
                    mb['closing_mc'] = cb_info['mc']

        # Global monthly summary (yearly mode)
        global_monthly_summary = []
        active_global_outs = [global_monthly[m]['expense'] for m in range(1, 13) if global_monthly[m]['expense'] > 0]
        global_out_mean, global_out_std = self._calc_stats(active_global_outs)
        for m in range(1, 13):
            gb = global_monthly[m]
            g_in = round(gb['income'], 2)
            g_out = round(gb['expense'], 2)
            g_net = round(gb['income'] - gb['expense'], 2)
            g_pct = round(((g_out - global_out_mean) / global_out_mean) * Decimal('100'), 1) if (global_out_mean > 0 and g_out > 0) else None
            g_z = round((g_out - global_out_mean) / global_out_std, 2) if (global_out_std > 0 and g_out > 0) else None
            g_level, g_label, g_badge = self._classify_deviation(g_pct, z_score=g_z) if g_out > 0 else ('normal', '-', 'badge-ghost')
            cb_entry = month_closing_balances.get(m, {'balance_mc': None, 'delta_mc': None, 'delta_pct': None})
            global_monthly_summary.append({
                'month': m,
                'name': gb['name'],
                'short': gb['short'],
                'income': g_in,
                'expense': g_out,
                'net_flow': g_net,
                'count': gb['count'],
                'dev_pct': g_pct,
                'z_score': g_z,
                'level': g_level,
                'label': g_label,
                'badge_class': g_badge,
                'closing_balance': cb_entry['balance_mc'],
                'closing_delta': cb_entry['delta_mc'],
                'closing_delta_pct': cb_entry['delta_pct'],
            })

        grand_in_r = round(grand_income, 2)
        grand_out_r = round(grand_expense, 2)
        grand_net_r = round(grand_income - grand_expense, 2)
        active_accounts_count = sum(1 for r in account_reports if r['tx_count'] > 0)

        active_reports = [r for r in account_reports if r['tx_count'] > 0]
        chart_data = {
            'mode': mode,
            'currency': main_currency.code,
            'account_labels': [r['name'] for r in active_reports],
            'account_incomes': [float(r['total_in']) for r in active_reports],
            'account_expenses': [float(r['total_out']) for r in active_reports],
            'account_net_flows': [float(r['net_flow']) for r in active_reports],
            'month_labels': [str(m['short']) for m in global_monthly_summary],
            'month_incomes': [float(m['income']) for m in global_monthly_summary],
            'month_expenses': [float(m['expense']) for m in global_monthly_summary],
            'month_net_flows': [float(m['net_flow']) for m in global_monthly_summary],
            'month_closing_balances': [float(m['closing_balance']) if m['closing_balance'] is not None else None for m in global_monthly_summary],
            'month_avg_expense': float(global_out_mean),
            'month_dev_pcts': [float(m['dev_pct']) if m['dev_pct'] is not None else 0.0 for m in global_monthly_summary],
        }

        # Historical external expense averages & health indicators across ALL accounts (read-only)
        all_ext_exp_qs = Transaction.objects.select_related(
            'from_account', 'from_account__currency', 'tag', 'exchange_rate'
        ).filter(
            Q(from_account__owner=request.user) | Q(user=request.user),
            transaction_type='-',
            hold=False,
            internal=False,
            opening=False,
        ).exclude(from_account__visible=False)
        all_ext_exp_list = list(all_ext_exp_qs)
        to_mc_hist = self._build_tx_converter(all_ext_exp_list, main_currency_pk)

        ext_global_months = {}
        ext_global_total = Decimal('0')
        ext_global_count = 0
        ext_untagged_total = Decimal('0')
        ext_untagged_count = 0
        ext_by_acc = {}

        for tx in all_ext_exp_list:
            val = to_mc_hist(tx)
            ym = (tx.date.year, tx.date.month)
            ext_global_months[ym] = ext_global_months.get(ym, Decimal('0')) + val
            ext_global_total += val
            ext_global_count += 1
            if not tx.tag_id:
                ext_untagged_total += val
                ext_untagged_count += 1

            if tx.from_account_id:
                akey = str(tx.from_account_id)
                aname = tx.from_account.name
                acode = tx.from_account.currency.code
            else:
                akey = '__none__'
                aname = _('(No Account / Reconciliation)')
                acode = main_currency.code

            entry = ext_by_acc.setdefault(akey, {'name': aname, 'currency': acode, 'total': Decimal('0'), 'count': 0, 'months': {}})
            entry['total'] += val
            entry['count'] += 1
            entry['months'][ym] = entry['months'].get(ym, Decimal('0')) + val

        ext_n_months = len(ext_global_months)
        ext_global_month_vals = list(ext_global_months.values())
        ext_overall_mean, ext_overall_std = self._calc_stats(ext_global_month_vals)
        ext_overall_avg_month = round(ext_global_total / Decimal(ext_n_months), 2) if ext_n_months else Decimal('0.00')
        ext_overall_avg_tx = round(ext_global_total / Decimal(ext_global_count), 2) if ext_global_count else Decimal('0.00')
        ext_overall_median = self._calc_median(ext_global_month_vals)
        ext_overall_cv = round((ext_overall_std / ext_overall_mean) * Decimal('100'), 1) if (ext_n_months >= 2 and ext_overall_mean > 0) else None
        ext_overall_stab_label, ext_overall_stab_badge = self._stability(ext_overall_cv, ext_n_months)
        ext_overall_runway = round(total_visible_balance / ext_overall_avg_month, 1) if ext_overall_avg_month > 0 else None

        savings_rate = round(((period_ext_in_all - period_ext_out_all) / period_ext_in_all) * Decimal('100'), 1) if period_ext_in_all > 0 else None
        untagged_pct = round((ext_untagged_total / ext_global_total) * Decimal('100'), 1) if ext_global_total > 0 else Decimal('0.0')
        tagging_completeness = round(Decimal('100') - untagged_pct, 1) if ext_global_total > 0 else Decimal('100.0')

        burn_rate_projection = None
        if mode == 'month' and year == today.year and month == today.month and period_ext_out_all > 0:
            days_in_month = calendar.monthrange(year, month)[1]
            elapsed = max(today.day, 1)
            burn_rate_projection = round((period_ext_out_all / Decimal(elapsed)) * Decimal(days_in_month), 2)

        ext_account_averages = []
        allowed_acc_keys = set(txs_by_acc.keys())
        for akey, entry in ext_by_acc.items():
            if selected_account_id and akey not in allowed_acc_keys:
                continue
            m_vals = list(entry['months'].values())
            m_act = len(m_vals)
            a_mean, a_std = self._calc_stats(m_vals)
            a_med = self._calc_median(m_vals)
            a_min = round(min(m_vals), 2) if m_vals else Decimal('0.00')
            a_max = round(max(m_vals), 2) if m_vals else Decimal('0.00')
            a_cv = round((a_std / a_mean) * Decimal('100'), 1) if (m_act >= 2 and a_mean > 0) else None
            stab_label, stab_badge = self._stability(a_cv, m_act)
            share_pct = round((entry['total'] / ext_global_total) * Decimal('100'), 1) if ext_global_total > 0 else Decimal('0.0')
            avg_act = round(entry['total'] / Decimal(m_act), 2) if m_act else Decimal('0.00')
            bal_mc = account_balance_mc.get(akey)
            runway = round(bal_mc / avg_act, 1) if (bal_mc is not None and avg_act > 0) else None

            ext_account_averages.append({
                'name': entry['name'],
                'currency': entry['currency'],
                'balance_mc': round(bal_mc, 2) if bal_mc is not None else None,
                'total': round(entry['total'], 2),
                'share_pct': share_pct,
                'count': entry['count'],
                'active_months': m_act,
                'avg_per_active_month': avg_act,
                'avg_per_global_month': round(entry['total'] / Decimal(ext_n_months), 2) if ext_n_months else Decimal('0.00'),
                'median_month': a_med,
                'min_month': a_min,
                'max_month': a_max,
                'cv_pct': a_cv,
                'stability_label': stab_label,
                'stability_badge': stab_badge,
                'avg_per_tx': round(entry['total'] / Decimal(entry['count']), 2) if entry['count'] else Decimal('0.00'),
                'runway_months': runway,
            })
        ext_account_averages.sort(key=lambda r: r['avg_per_active_month'], reverse=True)

        context = {
            'mode': mode,
            'year': year,
            'month': month,
            'month_name': self.MONTH_NAMES[month - 1][1],
            'months': self.MONTH_NAMES,
            'available_years': available_years,
            'all_accounts': all_user_accounts,
            'selected_account_id': selected_account_id,
            'tx_type_filter': tx_type_filter,
            'include_internal': include_internal,
            'main_currency': main_currency,
            'account_reports': account_reports,
            'deviations': deviations,
            'global_monthly_summary': global_monthly_summary,
            'global_out_mean': global_out_mean,
            'grand_income': grand_in_r,
            'grand_expense': grand_out_r,
            'grand_net_flow': grand_net_r,
            'total_tx_count': total_tx_count,
            'active_accounts_count': active_accounts_count,
            'total_accounts_count': len(account_reports),
            'total_visible_balance': total_visible_balance,
            'internal_share_pct': internal_share_pct,
            'period_internal_vol': round(period_internal_vol, 2),
            'period_internal_count': period_internal_count,
            'ext_global_total': round(ext_global_total, 2),
            'ext_global_count': ext_global_count,
            'ext_n_months': ext_n_months,
            'ext_overall_avg_month': ext_overall_avg_month,
            'ext_overall_avg_tx': ext_overall_avg_tx,
            'ext_overall_median': ext_overall_median,
            'ext_overall_cv': ext_overall_cv,
            'ext_overall_stab_label': ext_overall_stab_label,
            'ext_overall_stab_badge': ext_overall_stab_badge,
            'ext_overall_runway': ext_overall_runway,
            'ext_untagged_total': round(ext_untagged_total, 2),
            'ext_untagged_count': ext_untagged_count,
            'untagged_pct': untagged_pct,
            'tagging_completeness': tagging_completeness,
            'savings_rate': savings_rate,
            'burn_rate_projection': burn_rate_projection,
            'ext_account_averages': ext_account_averages,
            'has_closing_balance': has_closing_balance,
            'closing_balance_start': closing_balance_start,
            'closing_balance_end': closing_balance_end,
            'closing_balance_change_abs': closing_balance_change_abs,
            'closing_balance_change_pct': closing_balance_change_pct,
            'chart_data': chart_data,
        }
        return render(request, self.template_name, context)


@login_required
def serve_transaction_voucher(request, pk):
    """
    Securely serves a transaction's uploaded voucher after verifying authentication,
    object ownership (or superuser), and ensuring the resolved path stays inside MEDIA_ROOT.
    """
    tx = get_object_or_404(Transaction.objects.select_related('from_account'), pk=pk)
    if not request.user.is_superuser:
        owns_account = tx.from_account and tx.from_account.owner_id == request.user.pk
        owns_tx = tx.user_id == request.user.pk
        if not (owns_account or owns_tx):
            return HttpResponseForbidden(_("You do not have permission to access this voucher."))

    if not tx.voucher or not tx.voucher.name:
        raise Http404(_("Voucher not found."))

    media_root = os.path.realpath(settings.MEDIA_ROOT)
    file_path = os.path.realpath(tx.voucher.path)
    if not file_path.startswith(media_root + os.sep) or not os.path.isfile(file_path):
        raise Http404(_("Voucher file not found."))

    response = FileResponse(open(file_path, 'rb'), as_attachment=request.GET.get('download') == '1')
    response['X-Content-Type-Options'] = 'nosniff'
    return response


# SUPERUSER USER MANAGEMENT VIEWS


class AdminUserListView(SuperuserRequiredMixin, View):
    """Lists all registered users with their accounts, balances, tags, and summary metrics."""
    template_name = 'partials/users/list.html'

    def get(self, request, *args, **kwargs):
        User = get_user_model()
        query = (request.GET.get('q') or '').strip()

        users_qs = User.objects.select_related('main_currency__currency').order_by('-is_superuser', '-date_joined', 'id')
        if query:
            users_qs = users_qs.filter(
                Q(username__icontains=query) |
                Q(first_name__icontains=query) |
                Q(last_name__icontains=query) |
                Q(email__icontains=query)
            )
        users = list(users_qs)
        exchange_rates = get_current_exchange_rates()

        user_rows = []
        total_accounts_all = 0
        total_tags_all = 0
        total_txs_all = 0
        active_users_count = 0
        superusers_count = 0

        for u in users:
            mc = u.main_currency.currency if hasattr(u, 'main_currency') and u.main_currency else None
            vis_accs = Account.objects.filter(owner=u, visible=True)
            hid_count = Account.objects.filter(owner=u, visible=False).count()
            vis_count = vis_accs.count()
            tags_count = Tag.objects.filter(user=u).count()
            txs_count = Transaction.objects.filter(Q(from_account__owner=u) | Q(user=u)).distinct().count()

            balance_mc = None
            assigned_mc = None
            if mc:
                bal_grouped = vis_accs.values('currency').annotate(total=Sum('current_balance'))
                balance_mc = convert_all(bal_grouped, mc.pk, exchange_rates)
                mt_grouped = MoneyTag.objects.filter(account__owner=u, account__visible=True).values(
                    currency=F('account__currency')
                ).annotate(total=Sum('amount'))
                assigned_mc = convert_all(mt_grouped, mc.pk, exchange_rates)

            if u.is_active:
                active_users_count += 1
            if u.is_superuser:
                superusers_count += 1
            total_accounts_all += vis_count + hid_count
            total_tags_all += tags_count
            total_txs_all += txs_count

            user_rows.append({
                'user': u,
                'main_currency': mc,
                'visible_accounts': vis_count,
                'hidden_accounts': hid_count,
                'balance_mc': balance_mc,
                'assigned_mc': assigned_mc,
                'available_mc': (balance_mc - assigned_mc) if (balance_mc is not None and assigned_mc is not None) else None,
                'tags_count': tags_count,
                'txs_count': txs_count,
            })

        context = {
            'user_rows': user_rows,
            'query': query,
            'total_users': len(users),
            'active_users': active_users_count,
            'superusers_count': superusers_count,
            'total_accounts_all': total_accounts_all,
            'total_tags_all': total_tags_all,
            'total_txs_all': total_txs_all,
        }
        return render(request, self.template_name, context)


class AdminUserDetailView(SuperuserRequiredMixin, View):
    """Displays complete read-only overview of a registered user: KPIs, liquidity, accounts, tags, recent txs."""
    template_name = 'partials/users/detail.html'

    def get(self, request, pk, *args, **kwargs):
        User = get_user_model()
        target_user = get_object_or_404(User.objects.select_related('main_currency__currency'), pk=pk)
        mc = target_user.main_currency.currency if hasattr(target_user, 'main_currency') and target_user.main_currency else None
        exchange_rates = get_current_exchange_rates()
        today = datetime.date.today()

        # Accounts (both visible and hidden, clearly flagged)
        accounts_qs = list(
            Account.objects.filter(owner=target_user)
            .select_related('currency')
            .annotate(
                assigned_total=Coalesce(Sum('accounts_money_tags__amount'), Decimal('0.00')),
                tx_count=Coalesce(Sum(Value(0)), 0),
            )
            .order_by('-visible', 'name')
        )
        tx_counts_by_acc = dict(
            Transaction.objects.filter(from_account__owner=target_user)
            .values('from_account_id')
            .annotate(c=Sum(Value(1)))
            .values_list('from_account_id', 'c')
        )

        account_rows = []
        liq_map = {}
        for acc in accounts_qs:
            bal_mc = convert_all([{'total': acc.current_balance, 'currency': acc.currency_id}], mc.pk, exchange_rates) if mc else None
            ass_mc = convert_all([{'total': acc.assigned_total, 'currency': acc.currency_id}], mc.pk, exchange_rates) if mc else None
            account_rows.append({
                'account': acc,
                'balance_mc': bal_mc,
                'assigned_mc': ass_mc,
                'available_native': acc.current_balance - acc.assigned_total,
                'tx_count': tx_counts_by_acc.get(acc.pk, 0),
            })
            if acc.visible:
                entry = liq_map.setdefault(acc.currency_id, {'currency': acc.currency, 'total': Decimal('0.00'), 'accounts': 0})
                entry['total'] += Decimal(acc.current_balance or 0)
                entry['accounts'] += 1

        total_balance_mc = convert_all(
            [{'total': e['total'], 'currency': c_pk} for c_pk, e in liq_map.items()],
            mc.pk, exchange_rates
        ) if mc else None

        total_assigned_mc = convert_all(
            MoneyTag.objects.filter(account__owner=target_user, account__visible=True)
            .values(currency=F('account__currency'))
            .annotate(total=Sum('amount')),
            mc.pk, exchange_rates
        ) if mc else None

        total_available_mc = (total_balance_mc - total_assigned_mc) if (total_balance_mc is not None and total_assigned_mc is not None) else None

        liquidity_rows = []
        for c_pk, e in liq_map.items():
            eq_mc = convert_all([{'total': e['total'], 'currency': c_pk}], mc.pk, exchange_rates) if mc else None
            share = round((eq_mc / total_balance_mc) * Decimal('100'), 1) if (eq_mc is not None and total_balance_mc and total_balance_mc > 0) else Decimal('0.0')
            liquidity_rows.append({
                'currency': e['currency'],
                'accounts': e['accounts'],
                'total_native': round(e['total'], 2),
                'eq_mc': eq_mc,
                'share_pct': share,
            })
        liquidity_rows.sort(key=lambda r: r['eq_mc'] if r['eq_mc'] is not None else Decimal('0'), reverse=True)

        # Monthly & overall indicators
        month_income = Decimal('0.00')
        month_expense = Decimal('0.00')
        avg_monthly_ext_exp = Decimal('0.00')
        runway_months = None
        if mc:
            m_txs = list(Transaction.objects.filter(
                Q(from_account__owner=target_user) | Q(user=target_user),
                date__year=today.year, date__month=today.month,
                hold=False, internal=False, opening=False
            ).exclude(from_account__visible=False).values(
                'amount', 'transaction_type', 'date', 'exchange_rate',
                from_account__currency=Case(
                    When(from_account__currency__isnull=False, then=F('from_account__currency')),
                    When(from_account__currency__isnull=True, then=Value(mc.pk)),
                )
            ))
            month_income = convert_all_transactions_amounts_to_main_currency_precisely(
                [t for t in m_txs if t['transaction_type'] == '+'], mc.pk
            )
            month_expense = convert_all_transactions_amounts_to_main_currency_precisely(
                [t for t in m_txs if t['transaction_type'] == '-'], mc.pk
            )

            all_ext_exp = list(Transaction.objects.filter(
                Q(from_account__owner=target_user) | Q(user=target_user),
                transaction_type='-', hold=False, internal=False, opening=False
            ).exclude(from_account__visible=False).values(
                'amount', 'date', 'exchange_rate',
                from_account__currency=Case(
                    When(from_account__currency__isnull=False, then=F('from_account__currency')),
                    When(from_account__currency__isnull=True, then=Value(mc.pk)),
                )
            ))
            if all_ext_exp:
                active_months = {(t['date'].year, t['date'].month) for t in all_ext_exp}
                total_hist_exp = convert_all_transactions_amounts_to_main_currency_precisely(all_ext_exp, mc.pk)
                avg_monthly_ext_exp = round(total_hist_exp / Decimal(len(active_months)), 2) if active_months else Decimal('0.00')
                if avg_monthly_ext_exp > 0 and total_balance_mc is not None:
                    runway_months = round(total_balance_mc / avg_monthly_ext_exp, 1)

        # Tags summary
        tags = list(
            Tag.objects.filter(user=target_user)
            .prefetch_related(Prefetch('money_tags', queryset=MoneyTag.objects.select_related('account', 'account__currency')))
            .order_by('name')
        )
        tag_rows = []
        for tag in tags:
            dist = []
            raw_items = []
            for mt in tag.money_tags.all():
                if mt.amount != 0 and mt.account.visible:
                    dist.append({'account': mt.account, 'amount': mt.amount})
                    raw_items.append({'total': mt.amount, 'currency': mt.account.currency_id})
            tag_total_mc = convert_all(raw_items, mc.pk, exchange_rates) if mc else None
            tag_spent_mc = convert_all_transactions_amounts_to_main_currency_precisely(
                tag.transactions.filter(
                    date__year=today.year, date__month=today.month,
                    transaction_type='-', hold=False, internal=False, opening=False
                ).exclude(from_account__visible=False).values(
                    'amount', 'from_account__currency', 'date', 'exchange_rate'
                ),
                mc.pk
            ) if mc else Decimal('0.00')
            tag_rows.append({
                'tag': tag,
                'total_mc': tag_total_mc,
                'spent_mc': tag_spent_mc,
                'distribution': dist,
            })
        tag_rows.sort(key=lambda r: r['total_mc'] if r['total_mc'] is not None else Decimal('0'), reverse=True)

        # Recent transactions
        recent_txs = list(
            Transaction.objects.filter(Q(from_account__owner=target_user) | Q(user=target_user))
            .select_related('from_account', 'from_account__currency', 'tag')
            .distinct()
            .order_by('-date', '-id')[:15]
        )
        total_txs_count = Transaction.objects.filter(Q(from_account__owner=target_user) | Q(user=target_user)).distinct().count()

        context = {
            'target_user': target_user,
            'main_currency': mc,
            'total_balance_mc': total_balance_mc,
            'total_assigned_mc': total_assigned_mc,
            'total_available_mc': total_available_mc,
            'month_income': month_income,
            'month_expense': month_expense,
            'month_cash_flow': month_income - month_expense,
            'avg_monthly_ext_exp': avg_monthly_ext_exp,
            'runway_months': runway_months,
            'total_txs_count': total_txs_count,
            'account_rows': account_rows,
            'liquidity_rows': liquidity_rows,
            'tag_rows': tag_rows,
            'recent_txs': recent_txs,
        }
        return render(request, self.template_name, context)


class AdminUserUpdateView(SuperuserRequiredMixin, View):
    """Allows a superuser to modify a user's profile, email, main currency, flags, and password."""
    template_name = 'partials/users/edit.html'

    def _get_initial(self, target_user):
        mc = target_user.main_currency.currency if hasattr(target_user, 'main_currency') and target_user.main_currency else None
        return {'main_currency': mc.pk if mc else None}

    def get(self, request, pk, *args, **kwargs):
        target_user = get_object_or_404(get_user_model(), pk=pk)
        form = AdminUserEditForm(instance=target_user, initial=self._get_initial(target_user))
        return render(request, self.template_name, {'form': form, 'target_user': target_user})

    def post(self, request, pk, *args, **kwargs):
        target_user = get_object_or_404(get_user_model(), pk=pk)
        form = AdminUserEditForm(request.POST, instance=target_user)
        if form.is_valid():
            with transaction.atomic():
                user = form.save(commit=False)

                # Prevent accidental self-lockout
                if user.pk == request.user.pk:
                    if not user.is_superuser or not user.is_active:
                        user.is_superuser = True
                        user.is_active = True
                        messages.warning(request, _("You cannot remove your own superuser role or deactivate yourself."))

                new_password = form.cleaned_data.get('new_password')
                if new_password:
                    user.set_password(new_password)

                user.save()

                if new_password and user.pk == request.user.pk:
                    update_session_auth_hash(request, user)

                selected_currency = form.cleaned_data.get('main_currency')
                if selected_currency:
                    MainCurrency.objects.update_or_create(
                        user=user,
                        defaults={'currency': selected_currency}
                    )

            messages.success(request, _("User '%(name)s' data updated successfully.") % {'name': user.username or user.email})
            return redirect('admin_user_detail', pk=user.pk)

        return render(request, self.template_name, {'form': form, 'target_user': target_user})