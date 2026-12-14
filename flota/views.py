from django.contrib import messages
from django.contrib.auth.decorators import login_required
from django.db import transaction
from django.db.models import Q
from django.http import JsonResponse
from django.shortcuts import get_object_or_404, redirect, render
from django.urls import reverse
from django.utils import timezone
from django.views.decorators.http import require_POST

from arriendos.models import Arriendo
from cuentas.permisos import puedeExportar, puedeGestionar, requiere_rol_exportador, requiere_rol_gestion
from horometros.services import fuenteSugerida
from mantencion.forms import ServicioPlanForm
from mantencion.models import OrdenTrabajo, PlanMantencion, ServicioPlan
from mantencion.services import pronosticoMantencion
from vilas_motor.exportacion import marca_de_tiempo, respuesta_excel

from .exportacion import construir_libro_flota, construir_libro_historial
from .forms import EquipoForm, TipoEquipoForm
from .models import Equipo, TipoEquipo
from .services import ESTADOS_SIN_DEVOLVER


def _filtrar_equipos(request):
    """Equipos que cumplen los filtros de la pantalla: estado, tipo, marca y texto.

    La lista y la exportación a Excel usan la misma función, así el archivo
    respeta exactamente lo que se está viendo en pantalla.
    """
    estados_validos = dict(Equipo.Estado.choices)
    estado = request.GET.get('estado') or ''
    if estado not in estados_validos:
        estado = ''

    tipo_id = request.GET.get('tipo') or ''
    tipo = TipoEquipo.objects.filter(pk=tipo_id).first() if tipo_id.isdigit() else None
    if tipo is None:
        tipo_id = ''

    marca = (request.GET.get('marca') or '').strip()
    marcas = list(
        Equipo.objects.exclude(marca__isnull=True).exclude(marca='')
        .values_list('marca', flat=True).distinct().order_by('marca')
    )
    if marca not in marcas:
        marca = ''

    texto = (request.GET.get('q') or '').strip()

    equipos = Equipo.objects.select_related('tipo_equipo').order_by('codigo')
    if estado:
        equipos = equipos.filter(estado=estado)
    if tipo is not None:
        equipos = equipos.filter(tipo_equipo=tipo)
    if marca:
        equipos = equipos.filter(marca=marca)
    if texto:
        equipos = equipos.filter(
            Q(codigo__icontains=texto)
            | Q(patente__icontains=texto)
            | Q(marca__icontains=texto)
            | Q(modelo__icontains=texto)
            | Q(numero_serie__icontains=texto)
        )

    resumen = []
    if estado:
        resumen.append(f'Estado: {estados_validos[estado]}')
    if tipo is not None:
        resumen.append(f'Tipo: {tipo.nombre}')
    if marca:
        resumen.append(f'Marca: {marca}')
    if texto:
        resumen.append(f'Búsqueda: «{texto}»')

    filtros = {
        'estado': estado,
        'tipo': tipo_id,
        'marca': marca,
        'q': texto,
        'activos': bool(resumen),
        'resumen': resumen,
        'marcas': marcas,
        'tipos': TipoEquipo.objects.order_by('nombre'),
        'estados_validos': estados_validos,
    }
    return equipos, filtros


def lista_equipos(request):
    """Inventario de la flota con filtros por estado, tipo, marca y texto.

    El desplegable de "Cambiar estado" sale de acá para que la pantalla y el modelo
    no puedan discrepar sobre qué estados existen.
    """
    equipos, filtros = _filtrar_equipos(request)
    equipos = list(equipos)
    pronosticos = pronosticoMantencion(equipos)
    # Plan de mantención de cada tipo de equipo (el primero creado, si hay varios),
    # para el botón "Editar plan" de la columna Acción.
    plan_por_tipo = {}
    for plan in PlanMantencion.objects.filter(
        tipo_equipo__in={e.tipo_equipo_id for e in equipos}
    ).order_by('id'):
        plan_por_tipo.setdefault(plan.tipo_equipo_id, plan.id)
    # OT sin cerrar por equipo: con una abierta no se puede asignar otra mantención.
    abiertas_por_equipo = {}
    for orden in OrdenTrabajo.objects.filter(
        equipo__in=equipos,
    ).exclude(estado=OrdenTrabajo.Estado.CERRADA).select_related('servicio_plan').order_by('-id'):
        abiertas_por_equipo.setdefault(orden.equipo_id, orden)
    for equipo in equipos:
        equipo.mantencion = pronosticos[equipo.id]
        equipo.plan_mantencion_id = plan_por_tipo.get(equipo.tipo_equipo_id)
        equipo.ot_abierta = abiertas_por_equipo.get(equipo.id)
    # Servicios del plan de cada tipo de equipo: el drawer "Asignar mantención"
    # filtra su select con esta lista según el equipo que abrió el diálogo.
    servicios_por_tipo = {}
    for servicio in ServicioPlan.objects.select_related('plan__tipo_equipo').order_by(
        'plan__tipo_equipo__nombre', 'intervalo_horas'
    ):
        tipo_equipo = servicio.plan.tipo_equipo
        servicios_por_tipo.setdefault(str(tipo_equipo.id), []).append({
            'id': servicio.id,
            'nombre': servicio.nombre,
            'intervalo': servicio.intervalo_horas,
            'unidad': tipo_equipo.unidad_corta,
        })
    vencidos = sum(1 for equipo in equipos if equipo.mantencion['alerta'] == 'VENCIDO')
    return render(request, 'flota/equipos.html', {
        'equipos': equipos,
        'estados': Equipo.Estado.choices,
        'estado_filtrado': filtros['estado'] or None,
        'etiqueta_estado_filtrado': filtros['estados_validos'].get(filtros['estado']),
        'filtros': filtros,
        'filtros_activos': filtros['activos'],
        'filtros_querystring': request.GET.urlencode(),
        'puede_exportar': puedeExportar(request.user),
        'puede_gestionar': puedeGestionar(request.user),
        'servicios_por_tipo': servicios_por_tipo,
        'vencidos': vencidos,
        'form_servicio': ServicioPlanForm(),
    })


def lista_tipos_equipo(request):
    """Categorías de equipos y su unidad de medida."""
    tipos = TipoEquipo.objects.order_by('nombre')
    return render(request, 'flota/tipos_equipo.html', {'tipos': tipos})


@requiere_rol_gestion
def crear_tipo_equipo(request):
    """Crea una categoría de equipo."""
    if request.method == 'POST':
        form = TipoEquipoForm(request.POST)
        if form.is_valid():
            form.save()
            return redirect('flota:tipos_equipo')
    else:
        form = TipoEquipoForm()
    return render(request, 'flota/crear_tipo_equipo.html', {'form': form})


@requiere_rol_gestion
def crear_equipo(request):
    """Crea un equipo en el inventario."""
    if request.method == 'POST':
        form = EquipoForm(request.POST)
        if form.is_valid():
            form.save()
            return redirect('flota:equipos')
    else:
        form = EquipoForm()
    return render(request, 'flota/crear_equipo.html', {'form': form})


@requiere_rol_gestion
def editar_equipo(request, pk):
    """Edita los datos de un equipo ya registrado.

    El código no se edita: se asignó al crear la ficha, automático o manual.
    """
    equipo = get_object_or_404(Equipo, pk=pk)
    estado_anterior = equipo.estado
    if request.method == 'POST':
        form = EquipoForm(request.POST, instance=equipo)
        if form.is_valid():
            # El estado no se guarda a pelo: pasa por cambiarEstado, que es quien
            # recuerda de dónde vino un equipo que entra a mantenimiento. Guardarlo
            # directo dejaba estado_previo desfasado y el cierre de la OT devolvía
            # la máquina a un estado equivocado.
            nuevo_estado = form.cleaned_data['estado']
            with transaction.atomic():
                equipo = form.save(commit=False)
                equipo.estado = estado_anterior
                equipo.save()
                if nuevo_estado != estado_anterior:
                    equipo.cambiarEstado(nuevo_estado)
            return redirect('flota:detalle_equipo', pk=equipo.pk)
    else:
        form = EquipoForm(instance=equipo)
    return render(request, 'flota/editar_equipo.html', {'form': form, 'equipo': equipo})


def detalle_equipo(request, pk):
    """Ficha del equipo con su historial de lecturas, OT y arriendos.

    El enlace para pedir el horómetro llega con la fuente ya elegida, porque el
    estado del equipo es el que dice a quién tiene sentido pedírselo.
    """
    equipo = get_object_or_404(
        Equipo.objects.select_related('tipo_equipo').prefetch_related(
            'lecturas', 'solicitudes_horometro', 'ordenes_trabajo', 'arriendos__cliente'
        ),
        pk=pk,
    )
    return render(request, 'flota/detalle_equipo.html', {
        'equipo': equipo,
        'mantencion': pronosticoMantencion([equipo])[equipo.id],
        'fuente_sugerida': fuenteSugerida(equipo),
        'puede_exportar': puedeExportar(request.user),
        'puede_gestionar': puedeGestionar(request.user),
        'form_servicio': ServicioPlanForm(),
    })


@login_required
@require_POST
@requiere_rol_gestion
def marcar_disponible(request, pk):
    """Devuelve un equipo a disponible, una vez terminado su arriendo.

    Mientras el arriendo siga vigente la máquina está comprometida con el
    cliente, así que el estado no cambia. Y solo vuelve lo que está afuera: un
    equipo en mantenimiento o de uso interno no "regresa" de un arriendo, y
    marcarlo disponible lo sacaba del taller con su OT todavía en curso.
    """
    equipo = get_object_or_404(Equipo, pk=pk)
    if equipo.estado in ESTADOS_SIN_DEVOLVER and not Arriendo.objects.vigentes().filter(equipo=equipo).exists():
        equipo.cambiarEstado(Equipo.Estado.DISPONIBLE)
    return redirect('arriendos:arriendos')


@login_required
@require_POST
@requiere_rol_gestion
def cambiar_estado(request, pk):
    """Cambia el estado de un equipo desde el inventario.

    Es la salida rápida para corregir a mano lo que el flujo no puede deducir: un
    equipo que quedó en faena, uno que vuelve del taller o uno que pasa a uso
    interno. Entrar a mantenimiento desde acá también recuerda de dónde se venía.
    """
    equipo = get_object_or_404(Equipo, pk=pk)
    try:
        equipo.cambiarEstado(request.POST.get('estado'))
        messages.success(request, f'Estado de {equipo.codigo}: {equipo.get_estado_display()}.')
    except ValueError:
        messages.error(request, 'Estado inválido: el equipo quedó como estaba.')
    return redirect('flota:equipos')


@login_required
def posiciones_flota(request):
    """Posiciones para el mapa de flota en vivo del dashboard.

    Solo viajan los equipos con coordenadas; el resto se cuenta aparte para que
    el panel pueda decir cuántos faltan en vez de mostrar un mapa vacío sin
    explicación.
    """
    equipos = Equipo.objects.select_related('tipo_equipo')
    con_ubicacion = equipos.exclude(latitud__isnull=True).exclude(longitud__isnull=True)

    posiciones = []
    for equipo in con_ubicacion.order_by('codigo'):
        posiciones.append({
            'codigo': equipo.codigo,
            'lat': float(equipo.latitud),
            'lng': float(equipo.longitud),
            'estado': equipo.estado,
            'estado_etiqueta': equipo.get_estado_display(),
            'tipo': equipo.tipo_equipo.nombre,
            'marca': equipo.marca or '',
            'modelo': equipo.modelo or '',
            'patente': equipo.patente or '',
            'horometro': str(equipo.horometro_actual),
            'detalle': ' · '.join(
                parte
                for parte in (equipo.tipo_equipo.nombre, equipo.marca, equipo.modelo)
                if parte
            ),
            'senal': equipo.ultima_senal.isoformat() if equipo.ultima_senal else None,
            'url': reverse('flota:detalle_equipo', args=[equipo.id]),
        })

    return JsonResponse({
        'posiciones': posiciones,
        'total': len(posiciones),
        'sin_ubicacion': equipos.count() - len(posiciones),
        'generado': timezone.now().isoformat(),
    })


@login_required
@requiere_rol_exportador
def exportar_flota(request):
    """Descarga el inventario en Excel, con los mismos filtros de la pantalla.

    Si la lista está filtrada, el archivo trae solo esos equipos: un export que
    ignora el filtro miente sobre lo que el usuario está viendo.
    """
    equipos, filtros = _filtrar_equipos(request)
    sufijo = ''
    if filtros['estado']:
        sufijo += f"_{filtros['estado'].lower()}"
    if filtros['activos'] and not sufijo:
        sufijo = '_filtrado'

    libro = construir_libro_flota(equipos)
    return respuesta_excel(libro, f'flota{sufijo}_{marca_de_tiempo()}.xlsx')


@login_required
@requiere_rol_exportador
def exportar_historial_equipo(request, pk):
    """Descarga el historial de mantención de un equipo en el formato del taller."""
    equipo = get_object_or_404(Equipo.objects.select_related('tipo_equipo'), pk=pk)
    libro = construir_libro_historial(equipo)
    return respuesta_excel(libro, f'historial_{equipo.codigo}_{marca_de_tiempo()}.xlsx')
