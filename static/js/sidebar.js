/*
 * Menú lateral plegable.
 *
 * El estado se guarda en localStorage ('oculta') y el script inline del head
 * lo aplica en <html> antes de pintar, para que no parpadee al recargar.
 */
(function () {
    'use strict';

    var boton = document.getElementById('sidebar-toggle');
    var raiz = document.documentElement;

    if (!boton) {
        return;
    }

    function refrescarBoton() {
        var oculta = raiz.classList.contains('sidebar-oculta');
        boton.setAttribute('aria-expanded', oculta ? 'false' : 'true');
        boton.setAttribute('aria-label', oculta ? 'Mostrar menú' : 'Ocultar menú');
        boton.title = oculta ? 'Mostrar menú' : 'Ocultar menú';
    }

    boton.addEventListener('click', function () {
        raiz.classList.toggle('sidebar-oculta');
        if (raiz.classList.contains('sidebar-oculta')) {
            localStorage.setItem('vilas-sidebar', 'oculta');
        } else {
            localStorage.removeItem('vilas-sidebar');
        }
        refrescarBoton();
    });

    refrescarBoton();
})();
