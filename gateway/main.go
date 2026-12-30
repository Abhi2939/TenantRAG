package main

import (
	"context"
	"encoding/json"
	"errors"
	"log"
	"log/slog"
	"net/http"
	"net/http/httputil"
	"net/url"
	"os"
	"os/signal"
	"syscall"
	"time"
	"crypto/rand"
	"encoding/hex"
	"net"
)

func health(w http.ResponseWriter, r *http.Request) {

	w.Header().Set("Content-Type", "application/json")
	data := map[string]string{"status": "ok"}

	if err := json.NewEncoder(w).Encode(data); err != nil {
		log.Printf("health: encode: %v", err)
	}
}

func newID() string {
	b := make([]byte,8)
	rand.Read(b)
	return hex.EncodeToString(b)
}

func requestID(next http.Handler) http.Handler {

	return http.HandlerFunc(func(w http.ResponseWriter,r *http.Request){

		id := newID()

		r.Header.Set("X-Request-ID",id)
		w.Header().Set("X-Request-ID",id)

		next.ServeHTTP(w,r)
	})

}

func logging(next http.Handler) http.Handler {

	return http.HandlerFunc(func(w http.ResponseWriter, r *http.Request) {

		start := time.Now()

		next.ServeHTTP(w, r)
		slog.Info("request",
			"method", r.Method,
			"path", r.URL.Path,
			"request-id", r.Header.Get("X-Request-ID"),
			"duration_us", time.Since(start).Microseconds(),
			
		)
	})
}

func main() {

	mux := http.NewServeMux()

	logger := slog.New(slog.NewJSONHandler(os.Stdout, nil))
	slog.SetDefault(logger)

	backendURL := os.Getenv("BACKEND_URL")
	if backendURL == "" {
		backendURL = "http://localhost:8000"
	}

	target, err := url.Parse(backendURL)
	if err != nil {
		log.Fatalf("bad BACKEND_URL: %v", err)
	}

	proxy := httputil.NewSingleHostReverseProxy(target)

	transport := http.DefaultTransport.(*http.Transport).Clone()
	transport.ResponseHeaderTimeout = 60 * time.Second
	proxy.Transport = transport

	proxy.ErrorHandler = func(w http.ResponseWriter, r *http.Request, err error) {
		status := http.StatusBadGateway

		var ne net.Error
		if errors.As(err, &ne) && ne.Timeout() {
			status = http.StatusGatewayTimeout
		}

		slog.Error("upstream error",
			"request_id", r.Header.Get("X-Request-ID"),
			"error", err.Error(),
			"status", status,
		)
		http.Error(w, "upstream error", status)
	}

	mux.HandleFunc("GET /health", health)
	mux.Handle("POST /query", proxy)
	mux.Handle("POST /ingest", proxy)

	port := os.Getenv("PORT")
	if port == "" {
		port = "8080"
	}
	addr := ":" + port

	srv := &http.Server{
		Addr:              addr,
		Handler:           requestID(logging(mux)),
		ReadHeaderTimeout: 5 * time.Second,
		IdleTimeout:       60 * time.Second,
	}

	ctx, stop := signal.NotifyContext(context.Background(), os.Interrupt, syscall.SIGTERM)
	defer stop()

	serverErr := make(chan error, 1)
	go func() {
		log.Printf("listening on %s", addr)
		if err := srv.ListenAndServe(); err != nil && !errors.Is(err, http.ErrServerClosed) {
			serverErr <- err
		}
	}()

	select {
	case err := <-serverErr:
		log.Fatalf("server error: %v", err)
	case <-ctx.Done():
		log.Println("shutdown signal received")
	}

	shutdownCtx, cancel := context.WithTimeout(context.Background(), 10*time.Second)
	defer cancel()
	if err := srv.Shutdown(shutdownCtx); err != nil {
		log.Printf("shutdown: %v", err)
	}
	log.Println("server stopped")

}
