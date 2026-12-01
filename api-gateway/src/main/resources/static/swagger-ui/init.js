SwaggerUIBundle({
  dom_id: '#swagger-ui',
  urls: [
    { name: '구매', url: '/docs/procurement' },
    { name: '사용자·인증', url: '/docs/auth' },
    { name: '부품', url: '/docs/item' },
    { name: '재고', url: '/docs/inventory' },
    { name: '판매', url: '/docs/sales' },
    { name: '알림', url: '/docs/notification' }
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
