// Lanzador de Mi Caja para Windows.
//
// Va en una carpeta junto a "sistema\" (Python portable con Flask y la app)
// y simplemente arranca sistema\python\python.exe sistema\app.py.
// Los datos (datos.db) quedan en la misma carpeta que MiCaja.exe.
package main

import (
	"bufio"
	"fmt"
	"net"
	"net/http"
	"os"
	"os/exec"
	"path/filepath"
	"time"
)

// version la completa compilar_windows.sh con la fecha/hora de compilacion.
var version = "desarrollo"

func main() {
	fmt.Println("============================================")
	fmt.Println("       MI CAJA - Sistema de Venta")
	fmt.Println("       Version:", version)
	fmt.Println("============================================")
	fmt.Println()

	exe, err := os.Executable()
	if err != nil {
		fallar(err.Error())
	}
	dir := filepath.Dir(exe)
	python := filepath.Join(dir, "sistema", "python", "python.exe")
	app := filepath.Join(dir, "sistema", "app.py")
	if _, err := os.Stat(python); err != nil {
		fallar("Falta la carpeta \"sistema\" al lado de MiCaja.exe.\n" +
			"Copia la carpeta MiCaja completa, no solo el .exe.")
	}

	cerrarAnterior()

	fmt.Println("Abriendo el sistema en tu navegador...")
	fmt.Println("(Para cerrar el sistema: cerra esta ventana)")
	fmt.Println()

	cmd := exec.Command(python, app)
	cmd.Dir = dir
	cmd.Env = append(os.Environ(), "MICAJA_DB="+filepath.Join(dir, "datos.db"))
	cmd.Stdin, cmd.Stdout, cmd.Stderr = os.Stdin, os.Stdout, os.Stderr
	if err := cmd.Run(); err != nil {
		fallar(err.Error())
	}
}

func ocupado() bool {
	c, err := net.DialTimeout("tcp", "127.0.0.1:5000", 300*time.Millisecond)
	if err != nil {
		return false
	}
	c.Close()
	return true
}

// cerrarAnterior le pide a una version que haya quedado abierta que se cierre,
// asi siempre arranca la version de esta carpeta.
func cerrarAnterior() {
	if !ocupado() {
		return
	}
	fmt.Println("Cerrando la version anterior que estaba abierta...")
	req, _ := http.NewRequest("POST", "http://127.0.0.1:5000/apagar", nil)
	req.Header.Set("X-MiCaja", "apagar")
	if resp, err := (&http.Client{Timeout: 3 * time.Second}).Do(req); err == nil {
		resp.Body.Close()
	}
	for i := 0; i < 20 && ocupado(); i++ {
		time.Sleep(250 * time.Millisecond)
	}
	if ocupado() {
		fallar("Hay otra ventana de Mi Caja abierta. Cerrala y volve a abrir MiCaja.exe.")
	}
}

func fallar(msg string) {
	fmt.Println()
	fmt.Println("ERROR:", msg)
	fmt.Println("Presiona Enter para cerrar.")
	bufio.NewReader(os.Stdin).ReadString('\n')
	os.Exit(1)
}
