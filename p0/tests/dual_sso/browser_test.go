package handler

import (
	"context"
	"net/http"
	"net/http/httptest"
	"os"
	"path/filepath"
	"strings"
	"testing"
	"time"

	apprepo "github.com/Tencent/WeKnora/internal/application/repository"
	appservice "github.com/Tencent/WeKnora/internal/application/service"
	"github.com/Tencent/WeKnora/internal/config"
	"github.com/Tencent/WeKnora/internal/types"
	"github.com/Tencent/WeKnora/internal/types/interfaces"
	secutils "github.com/Tencent/WeKnora/internal/utils"
	"github.com/gin-gonic/gin"
)

// F5: serve the compiled console only. Both bindings use the same issuer.
// F6: owner and viewer menus must be derived from separate KB memberships.
// F7: stale credentials cannot rehydrate the console after logout.
type browserUsers struct {
	interfaces.UserRepository
	issuer  string
	lookups int
}

func (r *browserUsers) GetUserByOIDCIdentity(ctx context.Context, issuer, subject string) (*types.User, error) {
	r.lookups++
	if issuer != r.issuer {
		return nil, os.ErrInvalid
	}
	return r.GetUserByID(ctx, subject)
}

func (r *browserUsers) GetUserByID(_ context.Context, id string) (*types.User, error) {
	switch id {
	case "bound":
		return &types.User{ID: id, TenantID: 42, Username: "staff", Email: "staff@example.test", IsActive: true, IsSystemAdmin: true}, nil
	case "viewer":
		return &types.User{ID: id, TenantID: 42, Username: "reader", Email: "reader@example.test", IsActive: true}, nil
	}
	return nil, apprepo.ErrUserNotFound
}

type browserTenant struct{ interfaces.TenantService }
type browserMembers struct{ interfaces.TenantMemberService }

func (browserTenant) GetTenantByID(_ context.Context, id uint64) (*types.Tenant, error) {
	if id != 42 {
		return nil, os.ErrInvalid
	}
	return &types.Tenant{ID: 42, Name: "CNZ Demo", Status: "active"}, nil
}

func (browserMembers) GetMembership(_ context.Context, id string, tenant uint64) (*types.TenantMember, error) {
	role := types.TenantRoleViewer
	if id == "bound" {
		role = types.TenantRoleOwner
	}
	return &types.TenantMember{UserID: id, TenantID: tenant, Role: role, Status: types.TenantMemberStatusActive}, nil
}

func (m browserMembers) ListByUser(ctx context.Context, id string) ([]*types.TenantMember, error) {
	row, err := m.GetMembership(ctx, id, 42)
	return []*types.TenantMember{row}, err
}

// F3: record revocation of both credentials for the bound local account.
type browserTokens struct{ syntheticOIDCTokenRepo }

func (r *browserTokens) GetTokenByValue(_ context.Context, value string) (*types.AuthToken, error) {
	r.mu.Lock()
	defer r.mu.Unlock()
	for _, token := range r.tokens {
		if token.Token == value {
			copy := *token
			return &copy, nil
		}
	}
	return nil, os.ErrNotExist
}

func (r *browserTokens) RevokeTokensByUserID(_ context.Context, id string) error {
	r.mu.Lock()
	defer r.mu.Unlock()
	for _, token := range r.tokens {
		if token.UserID != id {
			continue
		}
		if token.IsRevoked {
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
	dist := os.Getenv("CNZ_DIST")
	if _, err := os.Stat(filepath.Join(dist, "index.html")); err != nil || !filepath.IsAbs(dist) {
		t.Fatal("missing CNZ production build")
	}
	users := &browserUsers{issuer: idp}
	tokens := &browserTokens{}
	router := gin.New()
	server := httptest.NewUnstartedServer(router)
	defer server.Close()
	origin := "https://" + strings.Replace(server.Listener.Addr().String(), "127.0.0.1", "kb.test", 1)
	cfg := &config.Config{
		Tenant: &config.TenantConfig{}, FrontendBaseURL: origin, Auth: &config.AuthConfig{DefaultTenantMode: "tenantless"},
		OIDCAuth: &config.OIDCAuthConfig{
			Enable: true, PKCEEnabled: true, IssuerURL: idp, ClientID: "kb",
			ClientSecret: "synthetic-only", AuthorizationEndpoint: idp + "/authorize",
			TokenEndpoint: idp + "/token", UserInfoEndpoint: idp + "/userinfo",
			JwksURI: idp + "/jwks", Scopes: []string{"openid", "profile", "email"},
		},
	}
	svc := appservice.NewUserService(cfg, users, tokens, browserTenant{}, browserMembers{}, nil)
	h := NewAuthHandler(cfg, svc, browserTenant{}, nil, nil)
	router.Use(errorCapture())
	router.GET("/api/v1/auth/oidc/start", h.OIDCStart)
	router.GET("/api/v1/auth/oidc/callback", h.OIDCRedirectCallback)
	router.POST("/api/v1/auth/logout", h.Logout)
	router.GET("/api/v1/auth/config", h.GetAuthConfig)
	router.GET("/api/v1/auth/oidc/config", h.GetOIDCConfig)
	authorized := func(c *gin.Context) {
		ctx := c.Request.Context()
		token, ok := strings.CutPrefix(c.GetHeader("Authorization"), "Bearer ")
		user, tenant, err := svc.ValidateToken(ctx, token)
		if !ok || err != nil || tenant != 42 {
			c.AbortWithStatus(401)
			return
		}
		c.Request = c.Request.WithContext(context.WithValue(ctx, types.UserContextKey, user))
	}
	router.GET("/api/v1/auth/me", authorized, h.GetCurrentUser)
	router.GET("/api/v1/knowledge-bases", authorized, func(c *gin.Context) {
		c.JSON(200, gin.H{"success": true, "data": []string{}})
	})
	router.GET("/api/v1/organizations", authorized, func(c *gin.Context) {
		c.JSON(200, gin.H{"success": true, "data": gin.H{"organizations": []string{}}})
	})
	router.GET("/api/v1/shared-knowledge-bases", authorized, func(c *gin.Context) {
		c.JSON(200, gin.H{"success": true, "data": []string{}})
	})
	router.GET("/api/v1/models", authorized, func(c *gin.Context) {
		c.JSON(200, gin.H{"success": true, "data": []string{}})
	})
	files := http.FileServer(http.Dir(dist))
	router.NoRoute(func(c *gin.Context) {
		path := c.Request.URL.Path
		if c.Request.Method != "GET" || strings.HasPrefix(path, "/api/") {
			c.JSON(404, gin.H{"success": false})
			return
		}
		if path == "/" || path == "/login" || path == "/login/session-kept" || strings.HasPrefix(path, "/platform/") {
			c.File(filepath.Join(dist, "index.html"))
			return
		}
		files.ServeHTTP(c.Writer, c.Request)
	})
	server.StartTLS()
	if err := os.WriteFile("starting", []byte(origin), 0600); err != nil {
		t.Fatal(err)
	}
	if err := os.Rename("starting", "ready"); err != nil {
		t.Fatal(err)
	}
	for i := 0; i < 800; i++ {
		if _, err := os.Stat("done"); err == nil {
			server.Close()
			// F1/F2: the unbound subject did not receive a token pair.
			if users.lookups != 4 || tokens.count() != 4 {
				t.Fatal("unexpected bindings or grants")
			}
			counts := map[string]int{}
			for _, token := range tokens.tokens {
				counts[token.UserID]++
				if !token.IsRevoked {
					t.Fatal("expected both credentials revoked")
				}
			}
			if counts["bound"] != 2 || counts["viewer"] != 2 {
				t.Fatal("wrong credential owner")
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
