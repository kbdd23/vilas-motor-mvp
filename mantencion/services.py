from decimal import Decimal

from django.conf import settings
from django.utils import timezone

from flota.models import TipoEquipo
from horometros.models import LecturaHorometro

from .models import IntervaloServicioEquipo, OrdenTrabajo, ServicioPlan


def umbralesDeAlerta():
    """Margen de aviso por unidad de medida: {'HORAS': 100, 'KM': 1000}.

    Se lee de settings en cada llamada para que cambiarlo (o sobreescribirlo en
    una prueba) no exija reiniciar nada.
    """
    return {
        TipoEquipo.UnidadMedida.HORAS: settings.UMBRAL_ALERTA_HORAS,
        TipoEquipo.UnidadMedida.KM: settings.UMBRAL_ALERTA_KM,
    }


def umbralDeAlerta(tipo_equipo):
    """Margen en que un servicio pasa a "por vencer", en la unidad del tipo de equipo.

    Un mismo número no sirve para los dos: 100 horas de uso son semanas de
    trabajo de una grúa, pero 100 km son menos de un día de ruta de un camión.
    """
    umbrales = umbralesDeAlerta()
    return umbrales.get(tipo_equipo.unidad_medida, umbrales[TipoEquipo.UnidadMedida.HORAS])


def _con_miles(numero):
    """1000 -> '1.000', como se escriben los números en Chile."""
    return f'{numero:,}'.replace(',', '.')


def textoDeUmbrales():
    """Margen de aviso en palabras, para las bandejas: "100 horas o 1.000 km"."""
    umbrales = umbralesDeAlerta()
    return (
        f'{_con_miles(umbrales[TipoEquipo.UnidadMedida.HORAS])} horas o '
        f'{_con_miles(umbrales[TipoEquipo.UnidadMedida.KM])} km'
    )


class CalculadoraProximoServicio:
    """Calcula cuándo corresponde la próxima mantención de un equipo.

    Regla de negocio: un equipo pertenece a un tipo de equipo, que tiene planes,
    y cada plan tiene servicios con un intervalo. El próximo servicio es aquel
    cuyo vencimiento está más cerca, medido como la diferencia entre la lectura
    actual del equipo y la lectura de cierre de su última OT cerrada para ese
    servicio.

    El intervalo y las lecturas están en la unidad del tipo de equipo: horas de
    uso (horómetro) o kilómetros (kilometraje). La cuenta es la misma; lo que
    cambia es el margen de aviso, que sale de umbralDeAlerta si no se fija uno.
    """

    def __init__(self, umbral_alerta_horas=None):
        # Con un umbral fijo se usa ese para todos los equipos; sin él, cada uno
        # usa el de su unidad de medida.
        self.umbral_alerta_horas = umbral_alerta_horas

    def umbralPara(self, equipo):
        """Margen de aviso que corresponde al equipo."""
        if self.umbral_alerta_horas is not None:
            return self.umbral_alerta_horas
        return umbralDeAlerta(equipo.tipo_equipo)

    def serviciosDelEquipo(self, equipo):
        """Servicios con intervalo definido para el tipo de equipo."""
        return ServicioPlan.objects.filter(
            plan__tipo_equipo=equipo.tipo_equipo,
            intervalo_horas__isnull=False,
        )

    def ultimoHorometroMantencion(self, equipo, servicio):
        """Horómetro de cierre de la última OT cerrada para un servicio, o 0."""
        ultima = (
            OrdenTrabajo.objects.filter(
                equipo=equipo,
                servicio_plan=servicio,
                estado=OrdenTrabajo.Estado.CERRADA,
                horometro_cierre__isnull=False,
            )
            .order_by('-horometro_cierre')
            .first()
        )
        return ultima.horometro_cierre if ultima else Decimal('0.0')

    def horasRestantes(self, equipo, servicio):
        """Horas o km que faltan para vencer el intervalo del servicio (negativo si venció)."""
        ultimo = self.ultimoHorometroMantencion(equipo, servicio)
        horas_transcurridas = equipo.horometro_actual - ultimo
        return Decimal(self.intervaloPara(equipo, servicio)) - horas_transcurridas

    def intervaloPara(self, equipo, servicio):
        """Intervalo efectivo del servicio: el propio del equipo si existe, si no el del plan."""
        propio = (
            IntervaloServicioEquipo.objects.filter(equipo=equipo, servicio_plan=servicio)
            .values_list('intervalo_horas', flat=True)
            .first()
        )
        return propio if propio is not None else servicio.intervalo_horas

    def calcularProximoServicio(self, equipo):
        """Devuelve el próximo servicio a realizar, o None si el equipo no tiene servicios."""
        servicios = list(self.serviciosDelEquipo(equipo))
        if not servicios:
            return None
        return min(servicios, key=lambda servicio: self.horasRestantes(equipo, servicio))

    def estaEnAlerta(self, equipo, servicio=None):
        """True si el próximo servicio está dentro del umbral de alerta."""
        proximo = servicio or self.calcularProximoServicio(equipo)
        if proximo is None:
            return False
        return self.horasRestantes(equipo, proximo) <= self.umbralPara(equipo)

    def proximosServicios(self, equipos):
        """Versión en bloque de calcularProximoServicio/horasRestantes para varios equipos.

        Usa 3 consultas en total (servicios, último cierre por equipo y servicio e
        intervalos propios por equipo) en vez de una por cada equipo y servicio.
        Devuelve {id_equipo: (servicio | None, horas_restantes | None)}.
        """
        from django.db.models import Max

        equipos = list(equipos)
        servicios_por_tipo = {}
        for servicio in ServicioPlan.objects.filter(
            plan__tipo_equipo__in={e.tipo_equipo_id for e in equipos}, intervalo_horas__isnull=False
        ).select_related('plan'):
            servicios_por_tipo.setdefault(servicio.plan.tipo_equipo_id, []).append(servicio)

        cierres = {
            (fila['equipo_id'], fila['servicio_plan_id']): fila['ultimo']
            for fila in OrdenTrabajo.objects.filter(
                equipo__in=equipos, estado=OrdenTrabajo.Estado.CERRADA, horometro_cierre__isnull=False
            ).values('equipo_id', 'servicio_plan_id').annotate(ultimo=Max('horometro_cierre'))
        }

        intervalos_propios = {
            (fila['equipo_id'], fila['servicio_plan_id']): fila['intervalo_horas']
            for fila in IntervaloServicioEquipo.objects.filter(equipo__in=equipos).values(
                'equipo_id', 'servicio_plan_id', 'intervalo_horas'
            )
        }

        resultado = {}
        for equipo in equipos:
            mejor, mejor_horas = None, None
            for servicio in servicios_por_tipo.get(equipo.tipo_equipo_id, []):
                ultimo = cierres.get((equipo.id, servicio.id), Decimal('0.0'))
                intervalo = intervalos_propios.get((equipo.id, servicio.id), servicio.intervalo_horas)
                horas = Decimal(intervalo) - (equipo.horometro_actual - ultimo)
                if mejor_horas is None or horas < mejor_horas:
                    mejor, mejor_horas = servicio, horas
            resultado[equipo.id] = (mejor, mejor_horas)
        return resultado


def pronosticoMantencion(equipos, umbral_alerta_horas=None):
    """Próxima mantención de cada equipo según el plan de su tipo de equipo.

    Todo va en la unidad del equipo: horas para los que llevan horómetro y km
    para los que se miden por kilometraje. Devuelve {id_equipo: dict} con:
      - servicio: el servicio del plan que vence primero (o None si no hay plan).
      - horas_restantes: horas o km que faltan para ese servicio (negativo si venció).
      - horometro_objetivo: lectura (horómetro o kilometraje) en la que corresponde hacerlo.
      - horas_vencidas: atraso en positivo, solo si el servicio venció.
      - alerta: SIN_PLAN, VENCIDO, POR_VENCER o AL_DIA (misma regla que el dashboard).
      - unidad: 'h' u 'km', según cómo se mide el tipo de equipo.
      - umbral: margen de aviso aplicado, en esa misma unidad.
    """
    equipos = list(equipos)
    por_id = {equipo.id: equipo for equipo in equipos}
    calculadora = CalculadoraProximoServicio(umbral_alerta_horas=umbral_alerta_horas)
    intervalos_propios = {
        (fila['equipo_id'], fila['servicio_plan_id']): fila['intervalo_horas']
        for fila in IntervaloServicioEquipo.objects.filter(equipo__in=equipos).values(
            'equipo_id', 'servicio_plan_id', 'intervalo_horas'
        )
    }
    resultado = {}
    for id_equipo, (servicio, horas) in calculadora.proximosServicios(equipos).items():
        equipo = por_id[id_equipo]
        umbral = calculadora.umbralPara(equipo)
        if servicio is None:
            alerta, objetivo, intervalo = 'SIN_PLAN', None, None
        else:
            intervalo = intervalos_propios.get((id_equipo, servicio.id), servicio.intervalo_horas)
            objetivo = equipo.horometro_actual + horas
            if horas < 0:
                alerta = 'VENCIDO'
            elif horas <= umbral:
                alerta = 'POR_VENCER'
            else:
                alerta = 'AL_DIA'
        resultado[id_equipo] = {
            'servicio': servicio,
            'horas_restantes': horas,
            'horometro_objetivo': objetivo,
            'horas_vencidas': -horas if alerta == 'VENCIDO' else None,
            'alerta': alerta,
            'unidad': equipo.tipo_equipo.unidad_corta,
            'umbral': umbral,
            'intervalo': intervalo,
            'intervalo_plan': servicio.intervalo_horas if servicio else None,
            'intervalo_propio': bool(servicio and (id_equipo, servicio.id) in intervalos_propios),
        }
    return resultado


def registrarCierreDeOrden(orden, valor, usuario):
    """Cierra la OT y deja la lectura del técnico en el historial del equipo.

    Cerrar es el momento en que el dato real entra al sistema: la máquina se
    intervino con ese horómetro, así que la lectura nace validada y con fuente
    TECNICO, que es de quien viene el dato. El horómetro del equipo se mueve con
    ella, para que la calculadora del próximo servicio lea el mismo número que
    quedó en el historial.
    """
    lectura = LecturaHorometro.objects.create(
        equipo=orden.equipo,
        usuario=usuario,
        valor=valor,
        fecha_hora=timezone.now(),
        fuente=LecturaHorometro.Fuente.TECNICO,
        validada=True,
        observacion=f'Cierre {orden.numero_ot}',
    )
    orden.cerrar(valor)
    orden.equipo.actualizarHorometro(valor)
    return lectura


def otAbiertaDeEquipo(equipo, excluir=None):
    """OT sin cerrar de un equipo, o None si no tiene.

    Regla de negocio: una máquina no puede tener dos mantenciones abiertas a la
    vez. Si hay una PROGRAMADA o EN_CURSO, hay que terminarla antes de asignar
    otra; el formulario de OT y la lista de equipos preguntan acá.
    """
    abiertas = OrdenTrabajo.objects.filter(equipo=equipo).exclude(estado=OrdenTrabajo.Estado.CERRADA)
    if excluir is not None and excluir.pk:
        abiertas = abiertas.exclude(pk=excluir.pk)
    return abiertas.select_related('servicio_plan').order_by('-id').first()


def mensajeDeOTAbierta(orden):
    """Explica por qué el equipo no acepta otra mantención asignada."""
    servicio = orden.servicio_plan.nombre if orden.servicio_plan_id else 'Sin servicio'
    return (
        'No puedes asignar este servicio hasta no terminar el anterior: '
        f'{orden.numero_ot} · {servicio} · {orden.get_estado_display()}.'
    )
