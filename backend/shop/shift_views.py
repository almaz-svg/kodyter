import datetime
from django.db.models import Sum
from django.utils import timezone
from rest_framework.exceptions import PermissionDenied
from rest_framework.response import Response
from rest_framework.views import APIView
from .models import CashierShift, Order, OrderItem
from .security import lock_active_actor


def active_shift(user):
    return CashierShift.objects.filter(cashier=user, ended_at__isnull=True).first()


class ShiftView(APIView):
    def get(self, request):
        if not request.user.is_authenticated or request.user.role != 'CASHIER':
            raise PermissionDenied('Только кассир может просматривать смену.')
        shift = active_shift(request.user)
        if shift:
            return Response({'active': True, 'started_at': shift.started_at.isoformat()})
        return Response({'active': False})

    def post(self, request):
        if not request.user.is_authenticated or request.user.role != 'CASHIER':
            raise PermissionDenied('Только кассир может начать смену.')
        actor = lock_active_actor(request.user, ('CASHIER',))
        if active_shift(actor):
            return Response({'detail': 'Смена уже открыта.'}, status=409)
        shift = CashierShift.objects.create(cashier=actor)
        return Response({'active': True, 'started_at': shift.started_at.isoformat()}, status=201)

    def delete(self, request):
        if not request.user.is_authenticated or request.user.role != 'CASHIER':
            raise PermissionDenied('Только кассир может закончить смену.')
        actor = lock_active_actor(request.user, ('CASHIER',))
        shift = active_shift(actor)
        if not shift:
            return Response({'detail': 'Нет открытой смены.'}, status=409)
        shift.ended_at = timezone.now()
        shift.save(update_fields=['ended_at'])
        return Response({'active': False})


# After this hour (local time), unscheduled orders shift to tomorrow's plan.
PLAN_CUTOFF_HOUR = 18

class OrderPlanView(APIView):
    def get(self, request):
        if not request.user.is_authenticated or request.user.role not in ('CASHIER', 'ADMIN'):
            raise PermissionDenied('Только кассир или администратор может просматривать план заказа.')
        from django.db import models as dj_models
        now_local = timezone.localtime()
        today = now_local.date()
        tomorrow = today + datetime.timedelta(days=1)
        after_cutoff = now_local.hour >= PLAN_CUTOFF_HOUR
        active_statuses = ('NEW', 'CONFIRMED', 'PREPARING', 'READY', 'HANDED_OVER', 'IN_TRANSIT')

        def aggregate_items(orders_qs):
            rows = (
                OrderItem.objects
                .filter(order__in=orders_qs, is_missing=False)
                .values('name')
                .annotate(quantity=Sum('quantity'))
                .order_by('name')
            )
            return [{'name': r['name'], 'quantity': r['quantity']} for r in rows]

        base = Order.objects.filter(status__in=active_statuses)
        unscheduled = dj_models.Q(scheduled_date__isnull=True)
        # Before cutoff: unscheduled orders are today's; after: they belong to tomorrow.
        today_orders = base.filter(dj_models.Q(scheduled_date=today) | (unscheduled if not after_cutoff else dj_models.Q(pk__in=[])))
        tomorrow_orders = base.filter(dj_models.Q(scheduled_date=tomorrow) | (unscheduled if after_cutoff else dj_models.Q(pk__in=[])))

        return Response({
            'today': {
                'date': today.isoformat(),
                'items': aggregate_items(today_orders),
                'after_cutoff': after_cutoff,
            },
            'tomorrow': {
                'date': tomorrow.isoformat(),
                'items': aggregate_items(tomorrow_orders),
            },
        })
