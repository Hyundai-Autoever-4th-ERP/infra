SwaggerUIBundle({
  dom_id: '#swagger-ui',
  urls: [
    { name: '구매 (Procurement) · 백상준', url: '/docs/procurement' },
    { name: '사용자·인증 (User/Auth) · 백상준', url: '/docs/auth' },
    { name: '부품 (Item) · 송승준', url: '/docs/item' },
    { name: '재고 (Inventory) · 차원우', url: '/docs/inventory' },
    { name: '판매 (Sales) · 송승현', url: '/docs/sales' },
    { name: '알림 (Notification) · 송승준', url: '/docs/notification' }
  ],
  presets: [SwaggerUIBundle.presets.apis, SwaggerUIStandalonePreset],
  responseInterceptor(response) {
    if (new URL(response.url, window.location.href).pathname.startsWith('/docs/') && response.ok) {
      const spec = JSON.parse(response.text);
      spec.servers = [{ url: window.location.origin }];
      response.text = JSON.stringify(spec);
      response.data = response.text;
    }
    return response;
  },
  layout: 'StandaloneLayout',
  validatorUrl: null
});
