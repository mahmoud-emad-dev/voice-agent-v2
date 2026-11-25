<?php
/*
 * Plugin Name: Shopping assistant companion
 * Description: Loads the shopping assistant widget and declares the page actions it may take on this shop.
 *
 * A must-use plugin (wp-content/mu-plugins/). No secrets. Set AGENT and SITE below; the theme may override the
 * declaration's selectors with the `vagent_page_actions` filter. See docs/HOST-CONTRACT.md.
 */
defined('ABSPATH') || exit;

const VAGENT_AGENT = 'https://agent.example.com'; // the agent's https origin
const VAGENT_SITE = 'my-shop';                    // this shop's site id at the agent

// 1) Start a guest's WooCommerce session on the first front-end page load, so the cart the widget reads is the
// browser's own (docs/HOST-CONTRACT.md, "On a WooCommerce storefront").
add_action('wp_loaded', function () {
    if (is_admin() || wp_doing_ajax() || wp_doing_cron() || (defined('WP_CLI') && WP_CLI)) { return; }
    if (!function_exists('WC') || WC()->is_rest_api_request() || !WC()->session) { return; }
    if (!WC()->session->has_session()) { WC()->session->set_customer_session_cookie(true); }
});

// 2) Product SKU markers: the widget finds a product's card or page by its SKU.
$vagent_marker = function () {
    global $product;
    if ($product && $product->get_sku()) { printf('<span hidden data-vagent-sku="%s"></span>', esc_attr($product->get_sku())); }
};
add_action('woocommerce_before_shop_loop_item', $vagent_marker, 1);
add_action('woocommerce_before_single_product_summary', $vagent_marker, 1);

// 3) The assistant's picks: ?vagent_ids=SKU,SKU shows exactly these products, in this order.
add_action('pre_get_posts', function ($q) {
    if (is_admin() || !$q->is_main_query() || !isset($_GET['vagent_ids'])) { return; }
    if (!($q->is_post_type_archive('product') || $q->is_tax(get_object_taxonomies('product')) || $q->is_search())) { return; }
    $ids = [];
    foreach (array_slice(explode(',', sanitize_text_field(wp_unslash($_GET['vagent_ids']))), 0, 24) as $sku) {
        if (preg_match('/^[A-Za-z0-9_-]{1,40}$/', $sku) && ($id = wc_get_product_id_by_sku($sku))) { $ids[] = $id; }
    }
    $q->set('post__in', $ids ?: [0]);
    if (empty($_GET['orderby'])) { $q->set('orderby', 'post__in'); }
});

// 4) The declaration (the actions this shop allows, its own addresses) and the widget.
add_action('wp_footer', function () {
    if (is_admin() || !function_exists('wc_get_cart_url')) { return; }
    $site = apply_filters('vagent_page_actions', [
        'version' => 1,
        'platform' => 'woocommerce',
        'actions' => ['navigate', 'search', 'highlight', 'quick_view', 'select_options', 'cart_drawer'],
        'content' => '#content',
        'cart_drawer' => '.site-header-cart',
        'cart_count' => '.site-header-cart .count',
        'urls' => [
            'home' => home_url('/'),
            'shop' => wc_get_page_permalink('shop'),
            'cart' => wc_get_cart_url(),
            'checkout' => wc_get_checkout_url(),
        ],
    ]);
    printf('<script type="application/json" id="vagent-site">%s</script>', wp_json_encode($site, JSON_HEX_TAG | JSON_UNESCAPED_SLASHES));
    printf('<script type="module" src="%s/widget/widget.js" data-api="%s" data-site="%s"></script>',
        esc_url(VAGENT_AGENT), esc_url(VAGENT_AGENT), esc_attr(VAGENT_SITE));
});
