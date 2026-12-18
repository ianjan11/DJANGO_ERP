from celery import  shared_task
from django.core.management import call_command


@shared_task(name="data_exchange.tasks.purge_data_exchange_task")
def purge_data_exchange_task():
    call_command("purge_data_exchange")