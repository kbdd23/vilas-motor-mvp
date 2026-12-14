/*
 * Drawer "Intervalo del equipo": edita el intervalo de un servicio solo para
 * el equipo desde el que se abrió (tabla de Equipos o ficha). El plan no se
 * toca: el resto de los equipos del mismo tipo sigue con su intervalo.
 *
 * El POST va por fetch para no salir de la página: si valida, cierra el drawer
 * y recarga la pantalla (para recalcular la próxima mantención); si no,
 * muestra el error en el propio drawer.
 */
(function () {
    'use strict';

    var drawer = document.getElementById('drawer-servicio');
    var formulario = document.getElementById('formulario-servicio');
    var contexto = document.getElementById('drawer-servicio-contexto');
    var errores = document.getElementById('errores-servicio');
    var campoIntervalo = document.getElementById('id_intervalo_horas');
    var etiqueta = document.getElementById('etiqueta-intervalo');
    var ayuda = document.getElementById('ayuda-intervalo');

    if (!drawer || !formulario || !campoIntervalo) {
        return;
    }

    function mostrarError(mensaje) {
        if (!errores) {
            return;
        }
        errores.textContent = mensaje || '';
        errores.hidden = !mensaje;
    }

    document.querySelectorAll('[data-editar-servicio]').forEach(function (enlace) {
        enlace.addEventListener('click', function (evento) {
            evento.preventDefault();
            formulario.action = enlace.dataset.editarServicio;
            if (contexto) {
                contexto.textContent = enlace.dataset.contexto || '';
            }
            campoIntervalo.value = enlace.dataset.intervalo || '';
            if (etiqueta) {
                etiqueta.textContent = 'Intervalo (' + (enlace.dataset.unidad || '') + ')';
            }
            if (ayuda) {
                ayuda.textContent = 'Solo aplica a este equipo. El plan usa cada ' +
                    (enlace.dataset.intervaloPlan || '') + ' ' + (enlace.dataset.unidad || '') +
                    '. Vacío = volver al intervalo del plan.';
            }
            mostrarError('');
            drawer.showModal();
        });
    });

    drawer.querySelectorAll('[data-cerrar-drawer]').forEach(function (boton) {
        boton.addEventListener('click', function () {
            drawer.close();
        });
    });

    formulario.addEventListener('submit', function (evento) {
        evento.preventDefault();
        mostrarError('');
        fetch(formulario.action, {
            method: 'POST',
            body: new FormData(formulario),
            headers: {'X-Requested-With': 'XMLHttpRequest'},
            credentials: 'same-origin'
        }).then(function (respuesta) {
            return respuesta.json().catch(function () {
                return {ok: false, mensaje: 'No se pudo guardar el intervalo.'};
            });
        }).then(function (datos) {
            if (datos.ok) {
                drawer.close();
                window.location.reload();
                return;
            }
            mostrarError(datos.mensaje || 'No se pudo guardar el intervalo.');
        }).catch(function () {
            mostrarError('Error de conexión al guardar el intervalo.');
        });
    });
})();
