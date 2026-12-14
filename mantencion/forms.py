from django import forms

from flota.models import Equipo, TipoEquipo
from horometros.services import ValidadorDatos

from .models import OrdenTrabajo, OrdenTrabajoInsumo, PlanMantencion, ServicioPlan
from .services import mensajeDeOTAbierta, otAbiertaDeEquipo, pronosticoMantencion


class SelectDeEquipoConServicio(forms.Select):
    """Select de equipos de la OT. Cada opción lleva el tipo del equipo y el
    servicio que le toca según el pronóstico.

    Con eso la pantalla deja en el select de servicios solo los del plan de ese
    equipo (en horas o km, según cómo se mida) y marca el que corresponde,
    apenas se elige el equipo.
    """

    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)
        self._sugeridos = None

    def __deepcopy__(self, memo):
        copia = super().__deepcopy__(memo)
        copia._sugeridos = None
        return copia

    def serviciosSugeridos(self):
        """{id_equipo: id_servicio} con el próximo servicio de cada equipo.

        Se calcula al dibujar el select y una sola vez: un POST válido, que
        redirige sin dibujar el formulario, no paga el pronóstico.
        """
        if self._sugeridos is None:
            pronostico = pronosticoMantencion(Equipo.objects.select_related('tipo_equipo'))
            self._sugeridos = {
                id_equipo: datos['servicio'].id
                for id_equipo, datos in pronostico.items()
                if datos['servicio'] is not None
            }
        return self._sugeridos

    def create_option(self, name, value, label, selected, index, subindex=None, attrs=None):
        opcion = super().create_option(name, value, label, selected, index, subindex, attrs)
        equipo = getattr(value, 'instance', None)
        if equipo is not None:
            opcion['attrs']['data-tipo-equipo'] = equipo.tipo_equipo_id
            sugerido = self.serviciosSugeridos().get(equipo.id)
            if sugerido:
                opcion['attrs']['data-servicio-sugerido'] = sugerido
        return opcion


class SelectDeServicioPorTipo(forms.Select):
    """Select de servicios de la OT. Cada opción lleva el tipo de equipo de su
    plan, para que la pantalla muestre solo los del equipo elegido."""

    def create_option(self, name, value, label, selected, index, subindex=None, attrs=None):
        opcion = super().create_option(name, value, label, selected, index, subindex, attrs)
        servicio = getattr(value, 'instance', None)
        if servicio is not None:
            opcion['attrs']['data-tipo-equipo'] = servicio.plan.tipo_equipo_id
        return opcion


class OrdenTrabajoForm(forms.ModelForm):
    class Meta:
        model = OrdenTrabajo
        fields = ['equipo', 'servicio_plan', 'tipo', 'fecha_programada', 'observaciones']
        widgets = {
            'equipo': SelectDeEquipoConServicio(attrs={'data-equipo-de-ot': ''}),
            'servicio_plan': SelectDeServicioPorTipo(attrs={'data-servicio-de-ot': ''}),
            'tipo': forms.Select(attrs={'data-tipo-de-ot': ''}),
            'fecha_programada': forms.DateInput(attrs={'type': 'date'}),
        }

    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)
        # Cada servicio se ofrece con su intervalo en la unidad de su tipo de
        # equipo ("cada 250 h", "cada 10.000 km"): la lista mezcla planes de
        # máquinas que se miden distinto.
        servicio = self.fields['servicio_plan']
        servicio.queryset = ServicioPlan.objects.select_related('plan__tipo_equipo').order_by(
            'plan__tipo_equipo__nombre', 'intervalo_horas'
        )
        servicio.label_from_instance = etiquetaDeServicio
        servicio.empty_label = 'Sin servicio (correctiva)'
        # Al elegir el equipo, la pantalla (orden-servicio.js) deja solo los
        # servicios de su plan y marca el que le toca. Si el formulario llega con
        # el equipo ya elegido (?equipo=) y sin servicio, hace lo mismo al cargar.
        if (
            not self.is_bound
            and not self.instance.pk
            and self.initial.get('equipo')
            and not self.initial.get('servicio_plan')
        ):
            self.fields['equipo'].widget.attrs['data-sugerir-al-cargar'] = ''
        # Una OT en curso ya mandó su equipo al taller: cambiarle el equipo dejaría
        # esa máquina en mantenimiento para siempre y, al cerrar, "devolvería" una
        # que nunca entró. El equipo solo se corrige mientras la OT está programada.
        if self.instance.pk and self.instance.estado != OrdenTrabajo.Estado.PROGRAMADA:
            self.fields['equipo'].disabled = True
            self.fields['equipo'].help_text = 'La OT ya está en curso: el equipo no se puede cambiar.'

    def clean(self):
        datos = super().clean()
        equipo = datos.get('equipo')
        servicio = datos.get('servicio_plan')
        # Integridad de negocio: el servicio debe pertenecer al plan del tipo de equipo.
        if equipo and servicio and servicio.plan.tipo_equipo_id != equipo.tipo_equipo_id:
            self.add_error(
                'servicio_plan',
                f'El servicio «{servicio}» pertenece al plan de otro tipo de equipo; '
                f'elige un servicio del plan de {equipo.tipo_equipo}.',
            )
        # Una máquina no puede tener dos mantenciones abiertas: primero se cierra
        # (o se termina) la que ya está programada o en curso.
        if equipo:
            abierta = otAbiertaDeEquipo(equipo, excluir=self.instance)
            if abierta is not None:
                self.add_error(None, mensajeDeOTAbierta(abierta))
        return datos


class OrdenTrabajoInsumoForm(forms.ModelForm):
    """Insumo real usado en una OT.

    La OT llega por el constructor porque la regla de unicidad (un insumo una
    sola vez por OT) cruza un campo que el formulario no tiene: sin validarla
    acá, repetir un insumo reventaba con un IntegrityError (error 500).
    """

    class Meta:
        model = OrdenTrabajoInsumo
        fields = ['insumo', 'cantidad_usada', 'notas']

    def __init__(self, *args, orden=None, **kwargs):
        super().__init__(*args, **kwargs)
        self.orden = orden

    def clean_cantidad_usada(self):
        cantidad = self.cleaned_data['cantidad_usada']
        if cantidad is not None and cantidad <= 0:
            raise forms.ValidationError('La cantidad usada debe ser mayor que cero.')
        return cantidad

    def clean_insumo(self):
        insumo = self.cleaned_data['insumo']
        if (
            self.orden is not None
            and insumo is not None
            and self.orden.insumos.filter(insumo=insumo).exists()
        ):
            raise forms.ValidationError('Este insumo ya está registrado en esta OT.')
        return insumo


class CerrarOrdenForm(forms.Form):
    """Cierra una OT con la lectura que reportó el técnico.

    El equipo llega por el constructor porque la regla no depende solo del dato:
    la lectura no retrocede, y contra qué compararla lo sabe el equipo, no el
    formulario. El equipo también dice si se pide el horómetro (horas) o el
    kilometraje (km).
    """

    horometro_cierre = forms.DecimalField(
        label='Horómetro de cierre',
        max_digits=10,
        decimal_places=1,
    )

    def __init__(self, *args, equipo=None, **kwargs):
        super().__init__(*args, **kwargs)
        self.equipo = equipo
        if equipo is not None:
            self.fields['horometro_cierre'].label = (
                f'{equipo.nombre_lectura.capitalize()} de cierre ({equipo.unidad_corta})'
            )

    def clean_horometro_cierre(self):
        valor = self.cleaned_data['horometro_cierre']
        if self.equipo is not None and not ValidadorDatos().validar(self.equipo, valor):
            lectura = self.equipo.nombre_lectura
            raise forms.ValidationError(
                f'El {lectura} de cierre no puede ser menor al {lectura} actual del equipo.'
            )
        return valor


def etiquetaDeServicio(servicio):
    """"250 HORAS · Grúa horquilla (cada 250 h)": el intervalo con su unidad."""
    tipo = servicio.plan.tipo_equipo
    if servicio.intervalo_horas:
        return f'{servicio.nombre} · {tipo.nombre} (cada {servicio.intervalo_horas} {tipo.unidad_corta})'
    return f'{servicio.nombre} · {tipo.nombre}'


class SelectConUnidad(forms.Select):
    """Select de planes que deja en cada opción la unidad de su tipo de equipo
    (HORAS o KM).

    Con eso la pantalla marca la unidad del intervalo apenas se elige el plan,
    sin preguntarle al servidor.
    """

    def create_option(self, name, value, label, selected, index, subindex=None, attrs=None):
        opcion = super().create_option(name, value, label, selected, index, subindex, attrs)
        plan = getattr(value, 'instance', None)
        if plan is not None:
            opcion['attrs']['data-unidad'] = plan.tipo_equipo.unidad_medida
        return opcion


class PlanMantencionForm(forms.ModelForm):
    class Meta:
        model = PlanMantencion
        fields = ['tipo_equipo', 'nombre']

    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)
        # El tipo de equipo decide en qué se miden los intervalos del plan.
        self.fields['tipo_equipo'].label_from_instance = (
            lambda tipo: f'{tipo.nombre} (por {tipo.unidad_larga})'
        )


class ServicioPlanForm(forms.ModelForm):
    """Servicio de un plan. El intervalo se pide en dos campos: la cantidad y
    la unidad (horas o kilómetros).

    La unidad no se elige a mano: es la del tipo de equipo del plan, así que
    el campo viene bloqueado y se marca solo, al abrir el formulario y cada vez
    que se cambia el plan. Por eso tampoco se guarda en el servicio: se lee
    siempre del tipo de equipo.
    """

    unidad = forms.ChoiceField(
        label='Unidad',
        choices=[('', '—')] + list(TipoEquipo.UnidadMedida.choices),
        required=False,
        disabled=True,
        help_text='Se marca sola según el tipo de equipo del plan.',
    )

    class Meta:
        model = ServicioPlan
        fields = ['plan', 'nombre', 'intervalo_horas', 'unidad', 'descripcion']
        labels = {'intervalo_horas': 'Intervalo'}
        widgets = {'plan': SelectConUnidad(attrs={'data-plan-con-unidad': ''})}

    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)
        plan = self.fields['plan']
        plan.queryset = PlanMantencion.objects.select_related('tipo_equipo').order_by('nombre')
        plan.label_from_instance = lambda p: f'{p.nombre} — {p.tipo_equipo.nombre}'

        self.fields['unidad'].widget.attrs['data-unidad-del-plan'] = ''
        tipo = self._tipo_del_plan()
        if tipo:
            self.initial['unidad'] = tipo.unidad_medida

    def _tipo_del_plan(self):
        """Tipo de equipo del plan ya elegido (al editar, por ?plan= o en el POST)."""
        if self.instance.pk and self.instance.plan_id:
            return self.instance.plan.tipo_equipo
        id_plan = self.data.get('plan') if self.is_bound else self.initial.get('plan')
        if not id_plan:
            return None
        try:
            plan = PlanMantencion.objects.select_related('tipo_equipo').get(pk=id_plan)
        except (PlanMantencion.DoesNotExist, ValueError, TypeError):
            return None
        return plan.tipo_equipo


class IntervaloEquipoForm(forms.Form):
    """Intervalo propio de un servicio para un equipo puntual.

    El plan no se toca: solo cambia el cálculo de la próxima mantención de ese
    equipo. Vacío borra el intervalo propio y el equipo vuelve al del plan.
    """

    intervalo_horas = forms.IntegerField(
        label='Intervalo',
        min_value=1,
        required=False,
        help_text='Vacío vuelve a usar el intervalo del plan.',
    )
