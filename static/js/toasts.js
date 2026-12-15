/*
 * Notificación de pantalla completa.
 *
 * El aviso lo escribe el servidor (django.contrib.messages) y viaja con la página,
 * así que sobrevive al redirect del POST. Ocupa toda la pantalla y se cierra con
 * el botón "Confirmar" (o con Escape), para que una acción importante no pase
 * inadvertida.
 */
(function () {
    'use strict';

    var notificacion = document.getElementById('notificacion');

    if (!notificacion) {
        return;
    }

    var boton = document.getElementById('notificacion-confirmar');

    function alPresionarTecla(evento) {
        if (evento.key === 'Escape') {
            cerrar();
        }
    }

    function cerrar() {
        notificacion.remove();
        document.removeEventListener('keydown', alPresionarTecla);
    }

    if (boton) {
        boton.addEventListener('click', cerrar);
        boton.focus();
    }

    document.addEventListener('keydown', alPresionarTecla);
})();
