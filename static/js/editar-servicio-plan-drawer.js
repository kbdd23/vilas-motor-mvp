/*
 * Drawer "Editar servicio" de la pantalla Editar plan.
 *
 * Se abre desde el nombre, el intervalo o el botón Editar de la tabla de
 * servicios del plan, y rellena el formulario con los datos del servicio. El
 * POST va por fetch para no salir de la página: si valida, cierra el drawer y
 * recarga (para recalcular la próxima mantención); si no, muestra el error en
 * el propio drawer.
 */
(function () {
    'use strict';

    var drawer = document.getElementById('drawer-servicio-plan');
    var formulario = document.getElementById('formulario-servicio-plan');
    var contexto = document.getElementById('drawer-servicio-plan-contexto');
    var errores = document.getElementById('errores-servicio-plan');

    if (!drawer || !formulario) {
        return;
    }

    function campo(id) {
        return document.getElementById(id);
    }

    function mostrarError(mensaje) {
        if (!errores) {
            return;
        }
        errores.textContent = mensaje || '';
        errores.hidden = !mensaje;
    }

    document.querySelectorAll('[data-editar-servicio-plan]').forEach(function (enlace) {
        enlace.addEventListener('click', function (evento) {
            evento.preventDefault();
            formulario.action = enlace.dataset.editarServicioPlan;
            if (contexto) {
                contexto.textContent = enlace.dataset.contexto || '';
            }
            campo('id_plan').value = enlace.dataset.planId || '';
            campo('id_nombre').value = enlace.dataset.nombre || '';
            campo('id_intervalo_horas').value = enlace.dataset.intervalo || '';
            campo('id_descripcion').value = enlace.dataset.descripcion || '';
            mostrarError('');

            // La unidad se marca sola según el tipo de equipo del plan elegido.
            var plan = campo('id_plan');
            if (plan) {
                plan.dispatchEvent(new Event('change'));
            }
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
                return {ok: false, mensaje: 'No se pudo guardar el servicio.'};
            });
        }).then(function (datos) {
            if (datos.ok) {
                drawer.close();
                window.location.reload();
                return;
            }
            mostrarError(datos.mensaje || 'No se pudo guardar el servicio.');
        }).catch(function () {
            mostrarError('Error de conexión al guardar el servicio.');
        });
    });
})();
