import uuid
from urllib.parse import urlencode

from django.contrib import messages
from django.contrib.auth.decorators import login_required
from django.db import transaction
from django.db.models import Count, Q
from django.http import Http404, JsonResponse
from django.shortcuts import get_object_or_404, redirect, render
from django.urls import reverse
from django.utils.dateparse import parse_date
from django.views.decorators.http import require_POST

from cuentas.permisos import puedeExportar, requiere_rol_exportador, requiere_rol_gestion
from flota.models import Equipo, TipoEquipo
from flota.services import mensajeDeBloqueo, puedeEntrarAMantencion
from vilas_motor.exportacion import marca_de_tiempo, respuesta_excel

from .exportacion import construir_libro_ordenes

from .forms import (
    CerrarOrdenForm,
    IntervaloEquipoForm,
    OrdenTrabajoForm,
    OrdenTrabajoInsumoForm,
    PlanMantencionForm,
    ServicioPlanForm,
)
from .models import IntervaloServicioEquipo, OrdenTrabajo, PlanMantencion, ServicioPlan
from .services import pronosticoMantencion, registrarCierreDeOrden


def lista_planes(request):
    """Planes y servicios por tipo de equipo, con filtros por tipo y texto."""
    tipos = TipoEquipo.objects.order_by('nombre')
    tipo_equipo_id = request.GET.get('tipo_equipo') or ''
    tipo_equipo = tipos.filter(pk=tipo_equipo_id).first() if tipo_equipo_id.isdigit() else None
    if tipo_equipo is None:
        tipo_equipo_id = ''
    texto = (request.GET.get('q') or '').strip()

    planes = PlanMantencion.objects.select_related('tipo_equipo').annotate(
        total_servicios=Count('servicios')
    ).order_by('nombre')
    servicios = ServicioPlan.objects.select_related('plan__tipo_equipo').annotate(
        total_ots=Count('ordenes_trabajo')
    ).order_by('intervalo_horas')
    if tipo_equipo is not None:
        planes = planes.filter(tipo_equipo=tipo_equipo)
        servicios = servicios.filter(plan__tipo_equipo=tipo_equipo)
    if texto:
        planes = planes.filter(Q(nombre__icontains=texto) | Q(tipo_equipo__nombre__icontains=texto))
        servicios = servicios.filter(Q(nombre__icontains=texto) | Q(plan__nombre__icontains=texto))

    resumen = []
    if tipo_equipo is not None:
        resumen.append(f'Tipo de equipo: {tipo_equipo.nombre}')
    if texto:
        resumen.append(f'Búsqueda: «{texto}»')
    filtros = {
        'tipo_equipo': tipo_equipo_id,
        'q': texto,
        'activos': bool(resumen),
        'resumen': resumen,
        'tipos': tipos,
    }
    return render(request, 'mantencion/planes.html', {
        'planes': planes,
        'servicios': servicios,
        'filtros': filtros,
        'filtros_activos': filtros['activos'],
    })


ALERTAS_MANTENCION = [
    ('VENCIDO', 'Vencida'),
    ('POR_VENCER', 'Por vencer'),
    ('AL_DIA', 'Al día'),
    ('SIN_PLAN', 'Sin plan'),
]


def lista_mantenciones(request):
    """Equipos en mantenimiento ahora: plan, horómetro, pronóstico y OT abierta.

    Es la vista operativa del taller: lo primero que se mira de una máquina en
    mantenimiento es su plan, su horómetro y cuánto falta para la próxima
    mantención, además de la OT que la tiene en el taller. Se puede filtrar
    por tipo de equipo, marca, vencimiento y texto.
    """
    tipos = TipoEquipo.objects.order_by('nombre')
    marcas = list(
        Equipo.objects.exclude(marca__isnull=True).exclude(marca='')
        .values_list('marca', flat=True).distinct().order_by('marca')
    )
    tipo_equipo_id = request.GET.get('tipo_equipo') or ''
    tipo_equipo = tipos.filter(pk=tipo_equipo_id).first() if tipo_equipo_id.isdigit() else None
    if tipo_equipo is None:
        tipo_equipo_id = ''

    marca = (request.GET.get('marca') or '').strip()
    if marca not in marcas:
        marca = ''

    alerta = request.GET.get('alerta') or ''
    if alerta not in dict(ALERTAS_MANTENCION):
        alerta = ''

    texto = (request.GET.get('q') or '').strip()

    consulta = (
        Equipo.objects.filter(estado=Equipo.Estado.EN_MANTENIMIENTO)
        .select_related('tipo_equipo')
        .order_by('codigo')
    )
    if tipo_equipo is not None:
        consulta = consulta.filter(tipo_equipo=tipo_equipo)
    if marca:
        consulta = consulta.filter(marca=marca)
    if texto:
        consulta = consulta.filter(
            Q(codigo__icontains=texto)
            | Q(patente__icontains=texto)
            | Q(marca__icontains=texto)
            | Q(modelo__icontains=texto)
        )
    equipos = list(consulta)
    pronosticos = pronosticoMantencion(equipos)
    if alerta:
        equipos = [equipo for equipo in equipos if pronosticos[equipo.id]['alerta'] == alerta]
    planes_por_tipo = {}
    for plan in PlanMantencion.objects.filter(
        tipo_equipo__in={equipo.tipo_equipo_id for equipo in equipos}
    ).order_by('id'):
        planes_por_tipo.setdefault(plan.tipo_equipo_id, plan)
    abiertas = {}
    for orden in (
        OrdenTrabajo.objects.filter(equipo__in=equipos)
        .exclude(estado=OrdenTrabajo.Estado.CERRADA)
        .select_related('servicio_plan')
        .order_by('-id')
    ):
        abiertas.setdefault(orden.equipo_id, orden)
    for equipo in equipos:
        equipo.mantencion = pronosticos[equipo.id]
        equipo.plan_mantencion = planes_por_tipo.get(equipo.tipo_equipo_id)
        equipo.ot_abierta = abiertas.get(equipo.id)

    resumen = []
    if tipo_equipo is not None:
        resumen.append(f'Tipo de equipo: {tipo_equipo.nombre}')
    if marca:
        resumen.append(f'Marca: {marca}')
    if alerta:
        resumen.append(f'Vencimiento: {dict(ALERTAS_MANTENCION)[alerta]}')
    if texto:
        resumen.append(f'Búsqueda: «{texto}»')
    filtros = {
        'tipo_equipo': tipo_equipo_id,
        'marca': marca,
        'alerta': alerta,
        'q': texto,
        'activos': bool(resumen),
        'resumen': resumen,
        'tipos': tipos,
        'marcas': marcas,
        'alertas': ALERTAS_MANTENCION,
    }
    return render(request, 'mantencion/mantenciones.html', {
        'equipos': equipos,
        'filtros': filtros,
        'filtros_activos': filtros['activos'],
    })


def _filtrar_ordenes(request):
    """Órdenes de trabajo que cumplen los filtros de la pantalla.

    La lista y la exportación a Excel usan la misma función: el archivo trae
    exactamente lo que se está viendo.
    """
    estados_validos = dict(OrdenTrabajo.Estado.choices)
    tipos_validos = dict(OrdenTrabajo.Tipo.choices)

    estado = request.GET.get('estado') or ''
    if estado != 'ABIERTAS' and estado not in estados_validos:
        estado = ''

    tipo = request.GET.get('tipo') or ''
    if tipo not in tipos_validos:
        tipo = ''

    tipo_equipo_id = request.GET.get('tipo_equipo') or ''
    tipo_equipo = (
        TipoEquipo.objects.filter(pk=tipo_equipo_id).first()
        if tipo_equipo_id.isdigit()
        else None
    )
    if tipo_equipo is None:
        tipo_equipo_id = ''

    texto = (request.GET.get('q') or '').strip()

    desde = (request.GET.get('desde') or '').strip()
    hasta = (request.GET.get('hasta') or '').strip()
    fecha_desde = parse_date(desde) if desde else None
    fecha_hasta = parse_date(hasta) if hasta else None
    if fecha_desde is None:
        desde = ''
    if fecha_hasta is None:
        hasta = ''

    ordenes = OrdenTrabajo.objects.select_related('equipo', 'servicio_plan').order_by('-id')
    if estado == 'ABIERTAS':
        ordenes = ordenes.exclude(estado=OrdenTrabajo.Estado.CERRADA)
    elif estado:
        ordenes = ordenes.filter(estado=estado)
    if tipo:
        ordenes = ordenes.filter(tipo=tipo)
    if tipo_equipo is not None:
        ordenes = ordenes.filter(equipo__tipo_equipo=tipo_equipo)
    if texto:
        ordenes = ordenes.filter(
            Q(numero_ot__icontains=texto)
            | Q(equipo__codigo__icontains=texto)
            | Q(servicio_plan__nombre__icontains=texto)
        )
    if fecha_desde:
        ordenes = ordenes.filter(fecha_programada__gte=fecha_desde)
    if fecha_hasta:
        ordenes = ordenes.filter(fecha_programada__lte=fecha_hasta)

    resumen = []
    if estado == 'ABIERTAS':
        resumen.append('Estado: Abiertas (programadas o en curso)')
    elif estado:
        resumen.append(f'Estado: {estados_validos[estado]}')
    if tipo:
        resumen.append(f'Tipo: {tipos_validos[tipo]}')
    if tipo_equipo is not None:
        resumen.append(f'Tipo de equipo: {tipo_equipo.nombre}')
    if texto:
        resumen.append(f'Búsqueda: «{texto}»')
    if desde:
        resumen.append(f'Programada desde: {desde}')
    if hasta:
        resumen.append(f'Programada hasta: {hasta}')

    parametros = {
        'estado': estado,
        'tipo': tipo,
        'tipo_equipo': tipo_equipo_id,
        'q': texto,
        'desde': desde,
        'hasta': hasta,
    }
    filtros = {
        'estado': estado,
        'tipo': tipo,
        'tipo_equipo': tipo_equipo_id,
        'q': texto,
        'desde': desde,
        'hasta': hasta,
        'activos': bool(resumen),
        'resumen': resumen,
        'querystring': urlencode({k: v for k, v in parametros.items() if v}),
        'estados': OrdenTrabajo.Estado.choices,
        'tipos': OrdenTrabajo.Tipo.choices,
        'tipos_equipo': TipoEquipo.objects.order_by('nombre'),
    }
    return ordenes, filtros


def _render_lista(request, form_orden=None, abrir_orden=False):
    """Arma la lista de OTs, con el diálogo de alta listo para usar.

    El alta vive en un diálogo de la misma lista, así que el formulario se arma acá.
    El diálogo se abre solo cuando el POST no pasó la validación, para que el error
    quede a la vista; en el caso normal lo abre el navegador.
    """
    ordenes, filtros = _filtrar_ordenes(request)
    if form_orden is None:
        initial = {'equipo': request.GET.get('equipo')}
        if request.GET.get('servicio'):
            initial['servicio_plan'] = request.GET.get('servicio')
        form_orden = OrdenTrabajoForm(initial=initial)
    return render(request, 'mantencion/ordenes_trabajo.html', {
        'ordenes': ordenes,
        'form_orden': form_orden,
        'abrir_orden': abrir_orden,
        'filtros': filtros,
        'filtros_activos': filtros['activos'],
        'filtros_querystring': filtros['querystring'],
        'puede_exportar': puedeExportar(request.user),
    })


def lista_ordenes_trabajo(request):
    """Órdenes de trabajo programadas y ejecutadas."""
    return _render_lista(request)


@requiere_rol_gestion
def crear_plan(request):
    """Crea un plan de mantención para un tipo de equipo."""
    if request.method == 'POST':
        form = PlanMantencionForm(request.POST)
        if form.is_valid():
            plan = form.save()
            messages.success(request, f'Plan «{plan.nombre}» creado.')
            return redirect('mantencion:planes')
    else:
        # Desde la lista de equipos llega con el tipo ya elegido.
        form = PlanMantencionForm(initial={'tipo_equipo': request.GET.get('tipo_equipo')})
    return render(request, 'mantencion/crear_plan.html', {'form': form})


@requiere_rol_gestion
def editar_plan(request, pk):
    """Edita un plan de mantención y muestra sus servicios para modificarlos.

    Es el destino del botón "Editar plan" de la lista de equipos: con
    ?desde=equipos, guardar o cancelar devuelve a esa lista.
    """
    plan = get_object_or_404(PlanMantencion.objects.select_related('tipo_equipo'), pk=pk)
    desde_equipos = (request.POST.get('desde') or request.GET.get('desde')) == 'equipos'
    volver = 'flota:equipos' if desde_equipos else 'mantencion:planes'
    if request.method == 'POST':
        form = PlanMantencionForm(request.POST, instance=plan)
        if form.is_valid():
            form.save()
            messages.success(request, f'Plan «{plan.nombre}» actualizado.')
            return redirect(volver)
    else:
        form = PlanMantencionForm(instance=plan)
    return render(request, 'mantencion/editar_plan.html', {
        'form': form,
        'plan': plan,
        'servicios': plan.servicios.order_by('intervalo_horas'),
        'unidad': plan.tipo_equipo.unidad_corta,
        'desde_equipos': desde_equipos,
        'volver': volver,
        'form_servicio': ServicioPlanForm(),
    })


@require_POST
@requiere_rol_gestion
def borrar_plan(request, pk):
    """Borra un plan que no tiene servicios.

    Un plan con servicios no se puede borrar: el servicio depende de él (FK con
    PROTECT), así que primero hay que quitar sus servicios.
    """
    plan = get_object_or_404(PlanMantencion, pk=pk)
    if plan.servicios.count() == 0:
        plan.delete()
    return redirect('mantencion:planes')


@requiere_rol_gestion
def crear_servicio(request):
    """Crea un servicio (con su intervalo) dentro de un plan."""
    if request.method == 'POST':
        form = ServicioPlanForm(request.POST)
        if form.is_valid():
            servicio = form.save()
            messages.success(request, f'Servicio «{servicio.nombre}» agregado a {servicio.plan.nombre}.')
            return redirect('mantencion:planes')
    else:
        form = ServicioPlanForm(initial={'plan': request.GET.get('plan')})
    return render(request, 'mantencion/crear_servicio.html', {'form': form})


@requiere_rol_gestion
def editar_servicio(request, pk):
    """Edita un servicio (nombre, intervalo y descripción).

    Cambiar el intervalo redefine el plan hacia adelante: el historial de OTs no
    se toca, solo se recalcula cuánto falta para la próxima mantención.
    Con ?desde=equipos o ?desde=equipo&equipo=<id> guardar o cancelar vuelve a
    la pantalla desde la que se abrió el intervalo; con ?desde=plan&plan_origen=<id>
    vuelve a la edición de ese plan.
    """
    servicio = get_object_or_404(ServicioPlan, pk=pk)
    es_ajax = request.headers.get('X-Requested-With') == 'XMLHttpRequest'
    desde = request.POST.get('desde') or request.GET.get('desde') or ''
    equipo_id = request.POST.get('equipo') or request.GET.get('equipo')
    plan_origen_id = request.POST.get('plan_origen') or request.GET.get('plan_origen')
    if desde == 'equipos':
        volver = reverse('flota:equipos')
    elif desde == 'equipo' and str(equipo_id).isdigit() and Equipo.objects.filter(pk=equipo_id).exists():
        volver = reverse('flota:detalle_equipo', args=[equipo_id])
    elif (
        desde == 'plan'
        and str(plan_origen_id).isdigit()
        and PlanMantencion.objects.filter(pk=plan_origen_id).exists()
    ):
        volver = reverse('mantencion:editar_plan', args=[plan_origen_id])
    else:
        desde = ''
        equipo_id = ''
        plan_origen_id = ''
        volver = reverse('mantencion:planes')
    if request.method == 'POST':
        form = ServicioPlanForm(request.POST, instance=servicio)
        if form.is_valid():
            form.save()
            messages.success(request, f'Servicio «{servicio.nombre}» actualizado.')
            if es_ajax:
                return JsonResponse({'ok': True})
            return redirect(volver)
        if es_ajax:
            mensajes_error = [texto for lista in form.errors.values() for texto in lista]
            return JsonResponse({
                'ok': False,
                'errores': {campo: [str(e) for e in lista] for campo, lista in form.errors.items()},
                'mensaje': ' '.join(mensajes_error) or 'No se pudo guardar el servicio.',
            })
    else:
        form = ServicioPlanForm(instance=servicio)
    return render(request, 'mantencion/editar_servicio.html', {
        'form': form,
        'servicio': servicio,
        'volver': volver,
        'desde': desde,
        'equipo_id': equipo_id or '',
        'plan_origen_id': plan_origen_id or '',
    })


@requiere_rol_gestion
def intervalo_en_equipo(request, pk, equipo_id):
    """Guarda el intervalo propio de un servicio para un equipo puntual.

    El plan no se toca: solo cambia el cálculo de la próxima mantención de ese
    equipo. Un intervalo vacío borra el propio y vuelve al del plan.
    """
    servicio = get_object_or_404(ServicioPlan, pk=pk)
    equipo = get_object_or_404(Equipo.objects.select_related('tipo_equipo'), pk=equipo_id)
    if servicio.plan.tipo_equipo_id != equipo.tipo_equipo_id:
        raise Http404('El servicio no pertenece al plan del equipo.')

    es_ajax = request.headers.get('X-Requested-With') == 'XMLHttpRequest'
    desde = request.POST.get('desde') or request.GET.get('desde') or ''
    if desde == 'equipos':
        volver = reverse('flota:equipos')
    else:
        volver = reverse('flota:detalle_equipo', args=[equipo.id])
    if request.method != 'POST':
        return redirect(volver)

    form = IntervaloEquipoForm(request.POST)
    form.fields['intervalo_horas'].label = f'Intervalo ({equipo.unidad_corta})'
    if form.is_valid():
        valor = form.cleaned_data['intervalo_horas']
        if valor:
            IntervaloServicioEquipo.objects.update_or_create(
                equipo=equipo,
                servicio_plan=servicio,
                defaults={'intervalo_horas': valor},
            )
            messages.success(
                request,
                f'{equipo.codigo}: «{servicio.nombre}» queda cada {valor} {equipo.unidad_corta} solo para este equipo.',
            )
        else:
            IntervaloServicioEquipo.objects.filter(equipo=equipo, servicio_plan=servicio).delete()
            messages.success(
                request,
                f'{equipo.codigo}: «{servicio.nombre}» vuelve al intervalo del plan '
                f'(cada {servicio.intervalo_horas} {equipo.unidad_corta}).',
            )
        if es_ajax:
            return JsonResponse({'ok': True})
        return redirect(volver)

    if es_ajax:
        mensajes = [texto for lista in form.errors.values() for texto in lista]
        return JsonResponse({'ok': False, 'mensaje': ' '.join(mensajes) or 'Intervalo inválido.'})
    return redirect(volver)


@require_POST
@requiere_rol_gestion
def borrar_servicio(request, pk):
    """Borra un servicio que no está usado en ninguna OT.

    Un servicio con OTs es parte del historial: borrarlo dejaría huérfana la OT
    (FK con PROTECT), así que no se toca.
    """
    servicio = get_object_or_404(ServicioPlan, pk=pk)
    if servicio.ordenes_trabajo.count() == 0:
        servicio.delete()
    return redirect('mantencion:planes')


@requiere_rol_gestion
def crear_orden(request):
    """Programa una nueva OT desde el diálogo de la lista.

    El número se genera automáticamente (OT-0001...). No tiene página propia: el
    GET abre el diálogo sobre la lista, y un POST que no pasa la validación la
    devuelve con el diálogo abierto y el error a la vista.
    """
    if request.method == 'POST':
        form = OrdenTrabajoForm(request.POST)
        if form.is_valid():
            # El número sale del id, que solo existe después del INSERT. El valor
            # provisional es único por petición: con uno fijo ('TEMP'), dos altas
            # simultáneas chocaban con el UNIQUE de numero_ot. Todo va en una
            # transacción para que no quede una OT con el número provisional.
            with transaction.atomic():
                orden = form.save(commit=False)
                orden.numero_ot = f'TMP-{uuid.uuid4().hex[:16]}'
                orden.save()
                orden.numero_ot = f'OT-{orden.id:04d}'
                orden.save(update_fields=['numero_ot'])
            messages.success(request, f'Orden {orden.numero_ot} creada para {orden.equipo.codigo}.')
            return redirect('mantencion:detalle_orden', pk=orden.pk)
        return _render_lista(request, form_orden=form, abrir_orden=True)

    return _render_lista(request, abrir_orden=True)


@requiere_rol_gestion
def editar_orden(request, pk):
    """Edita una OT que aún no se cierra.

    Una OT CERRADA es historial de mantención: su horómetro de cierre alimenta la
    calculadora del próximo servicio, así que editarla cambiaría el pronóstico
    hacia atrás. Lo que se puede corregir se corrige antes de cerrar.
    """
    orden = get_object_or_404(OrdenTrabajo, pk=pk)
    if orden.estado == OrdenTrabajo.Estado.CERRADA:
        return redirect('mantencion:detalle_orden', pk=orden.pk)

    if request.method == 'POST':
        form = OrdenTrabajoForm(request.POST, instance=orden)
        if form.is_valid():
            form.save()
            messages.success(request, f'Orden {orden.numero_ot} actualizada.')
            return redirect('mantencion:detalle_orden', pk=orden.pk)
    else:
        form = OrdenTrabajoForm(instance=orden)
    return render(request, 'mantencion/editar_orden.html', {'form': form, 'orden': orden})


def _render_detalle(request, orden, form_cierre=None, abrir_cierre=False):
    """Arma la ficha de la OT con su diálogo de cierre listo para usar.

    El cierre vive en un diálogo de la ficha, así que el formulario se arma acá.
    El diálogo se abre solo cuando el POST no pasó la validación, para que el error
    quede a la vista; en el caso normal lo abre el navegador, o el enlace de la
    lista que llega con ?cerrar=1.
    """
    if form_cierre is None:
        form_cierre = CerrarOrdenForm(equipo=orden.equipo)
    return render(request, 'mantencion/detalle_orden.html', {
        'orden': orden,
        'form_cierre': form_cierre,
        'abrir_cierre': abrir_cierre or bool(request.GET.get('cerrar')),
    })


def detalle_orden(request, pk):
    """Ficha de una OT con sus insumos usados."""
    orden = get_object_or_404(
        OrdenTrabajo.objects.select_related('equipo__tipo_equipo', 'servicio_plan').prefetch_related(
            'insumos__insumo'
        ),
        pk=pk,
    )
    return _render_detalle(request, orden)


@requiere_rol_gestion
def registrar_insumo(request, pk):
    """Registra un insumo real usado en la OT."""
    orden = get_object_or_404(OrdenTrabajo, pk=pk)
    if request.method == 'POST':
        form = OrdenTrabajoInsumoForm(request.POST, orden=orden)
        if form.is_valid():
            orden.registrarInsumo(
                insumo=form.cleaned_data['insumo'],
                cantidad=form.cleaned_data['cantidad_usada'],
                notas=form.cleaned_data['notas'],
            )
            return redirect('mantencion:detalle_orden', pk=orden.pk)
    else:
        form = OrdenTrabajoInsumoForm(orden=orden)
    return render(request, 'mantencion/registrar_insumo.html', {'form': form, 'orden': orden})


@require_POST
@requiere_rol_gestion
def iniciar_orden(request, pk):
    """Pasa una OT de PROGRAMADA a EN_CURSO y manda el equipo al taller.

    Iniciar no es solo cambiar el estado de la orden: la máquina entra a
    mantenimiento y de ahí no sale hasta que la OT se cierre. Solo puede empezar un
    equipo en bodega o en uso interno; uno en faena está con el cliente, y uno ya
    en mantenimiento tiene su OT en curso. Cuando no se puede, el aviso sale como
    toast en la lista.
    """
    orden = get_object_or_404(OrdenTrabajo.objects.select_related('equipo'), pk=pk)
    if orden.estado == OrdenTrabajo.Estado.PROGRAMADA:
        if puedeEntrarAMantencion(orden.equipo):
            with transaction.atomic():
                orden.iniciar()
                orden.equipo.cambiarEstado(Equipo.Estado.EN_MANTENIMIENTO)
            messages.success(request, f'{orden.numero_ot} en curso: {orden.equipo.codigo} pasa a mantenimiento.')
        else:
            messages.error(request, mensajeDeBloqueo(orden.equipo))
    return redirect('mantencion:ordenes_trabajo')


@requiere_rol_gestion
def cerrar_orden(request, pk):
    """Cierra una OT en curso fijando el horómetro de cierre.

    Solo se cierra lo que ya arrancó: una PROGRAMADA primero se pasa a EN_CURSO.
    No tiene página propia: el formulario vive en un diálogo de la ficha y postea
    acá. El cierre deja la lectura del técnico en el historial del equipo, mueve su
    horómetro y lo devuelve al estado del que vino: un equipo interno sigue siendo
    interno después del taller.
    """
    orden = get_object_or_404(OrdenTrabajo.objects.select_related('equipo__tipo_equipo'), pk=pk)
    if orden.estado != OrdenTrabajo.Estado.EN_CURSO:
        return redirect('mantencion:detalle_orden', pk=orden.pk)

    if request.method == 'POST':
        form = CerrarOrdenForm(request.POST, equipo=orden.equipo)
        if form.is_valid():
            # Lectura, cierre, horómetro y estado del equipo van juntos: si uno
            # falla, ninguno queda a medias.
            with transaction.atomic():
                registrarCierreDeOrden(orden, form.cleaned_data['horometro_cierre'], request.user)
                orden.equipo.volverDeMantenimiento()
            messages.success(request, f'{orden.numero_ot} cerrada.')
            return redirect('mantencion:detalle_orden', pk=orden.pk)
        return _render_detalle(request, orden, form_cierre=form, abrir_cierre=True)

    return redirect('mantencion:detalle_orden', pk=orden.pk)


@require_POST
@requiere_rol_gestion
def borrar_orden(request, pk):
    """Borra una OT que aún no se cierra.

    Es la salida para un error de programación: se creó una OT que no correspondía
    y se quita del registro. Una CERRADA no se toca, es el historial del equipo.
    """
    orden = get_object_or_404(OrdenTrabajo, pk=pk)
    if orden.estado != OrdenTrabajo.Estado.CERRADA:
        orden.delete()
    return redirect('mantencion:ordenes_trabajo')


@login_required
@requiere_rol_exportador
def exportar_ordenes(request):
    """Descarga el historial de órdenes de trabajo en Excel.

    Respeta los filtros de la pantalla: el archivo trae exactamente lo que se
    está viendo.
    """
    ordenes, filtros = _filtrar_ordenes(request)
    if filtros['estado'] == 'ABIERTAS':
        sufijo = '_abiertas'
    elif filtros['activos']:
        sufijo = '_filtrado'
    else:
        sufijo = ''

    libro = construir_libro_ordenes(ordenes)
    return respuesta_excel(libro, f'ordenes_trabajo{sufijo}_{marca_de_tiempo()}.xlsx')
