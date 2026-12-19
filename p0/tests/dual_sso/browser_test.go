package handler

import (
	"context"
	"net/http/httptest"
	"os"
	"strings"
	"testing"
	"time"

	appservice "github.com/Tencent/WeKnora/internal/application/service"
	"github.com/Tencent/WeKnora/internal/config"
	"github.com/Tencent/WeKnora/internal/types"
	secutils "github.com/Tencent/WeKnora/internal/utils"
	"github.com/gin-gonic/gin"
)

// F3: record revocation of both credentials for the bound local account.
type browserTokens struct{ syntheticOIDCTokenRepo }

func (r *browserTokens) RevokeTokensByUserID(_ context.Context, id string) error {
	r.mu.Lock()
	defer r.mu.Unlock()
	for _, token := range r.tokens {
		if token.UserID != id || token.IsRevoked || len(r.tokens) != 2 {
			return os.ErrInvalid
		}
		token.IsRevoked = true
	}
	return nil
}

func TestCNZSharedBrowser(t *testing.T) {
	secutils.ResetSSRFWhitelistForTest()
	t.Setenv("SSRF_WHITELIST", "127.0.0.1")
	t.Cleanup(secutils.ResetSSRFWhitelistForTest)
	idp := os.Getenv("CNZ_TEST_IDP")
	if !strings.HasPrefix(idp, "https://127.0.0.1:") {
		t.Fatal("loopback issuer required")
	}
	users := &syntheticOIDCUserRepo{issuer: idp, subject: "bound",
		user: &types.User{ID: "account-42", Username: "staff", Email: "staff@example.test", IsActive: true}}
	tokens := &browserTokens{}
	router := gin.New()
	server := httptest.NewUnstartedServer(router)
	defer server.Close()
	origin := "https://" + strings.Replace(server.Listener.Addr().String(), "127.0.0.1", "kb.test", 1)
	cfg := &config.Config{
		FrontendBaseURL: origin, Auth: &config.AuthConfig{DefaultTenantMode: "tenantless"},
		OIDCAuth: &config.OIDCAuthConfig{
			Enable: true, PKCEEnabled: true, IssuerURL: idp, ClientID: "kb",
			ClientSecret: "synthetic-only", AuthorizationEndpoint: idp + "/authorize",
			TokenEndpoint: idp + "/token", UserInfoEndpoint: idp + "/userinfo",
			JwksURI: idp + "/jwks", Scopes: []string{"openid", "profile", "email"},
		},
	}
	svc := appservice.NewUserService(cfg, users, tokens, nil, nil, nil)
	h := NewAuthHandler(cfg, svc, nil, nil, nil)
	router.Use(errorCapture())
	router.GET("/api/v1/auth/oidc/start", h.OIDCStart)
	router.GET("/api/v1/auth/oidc/callback", h.OIDCRedirectCallback)
	router.POST("/api/v1/auth/logout", h.Logout)
	router.GET("/", func(c *gin.Context) { c.Data(200, "text/html", []byte("<title>Callback</title>")) })
	server.StartTLS()
	if err := os.WriteFile("ready", []byte(origin), 0600); err != nil {
		t.Fatal(err)
	}
	for i := 0; i < 800; i++ {
		if _, err := os.Stat("done"); err == nil {
			server.Close()
			// F1/F2: both subjects reached lookup. Only one pair was issued.
			if users.lookups != 2 || tokens.count() != 2 {
				t.Fatal("unexpected bindings or grants")
			}
			for _, token := range tokens.tokens {
				if !token.IsRevoked || token.UserID != "account-42" {
					t.Fatal("expected both credentials revoked")
				}
			}
			if err := os.WriteFile("revoked", nil, 0600); err != nil {
				t.Fatal(err)
			}
			return
		}
		time.Sleep(100 * time.Millisecond)
	}
	t.Fatal("F4: browser did not finish")
}
