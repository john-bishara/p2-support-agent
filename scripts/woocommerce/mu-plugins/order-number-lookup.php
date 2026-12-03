<?php
/**
 * Plugin Name: Order number lookup (local test store)
 * Description: The shop's own order number lives in order meta `_order_number` (WooCommerce assigns its own ids).
 *              Shows it as the order number and lets the REST API find an order by it:
 *              GET /wp-json/wc/v3/orders?order_number=1043
 *
 * Core WooCommerce has no REST filter for order meta. Shops that use custom order numbers run a plugin that does
 * the same (a sequential-order-number plugin, or this file). Read-only: it changes no data.
 */

defined( 'ABSPATH' ) || exit;

add_filter( 'woocommerce_order_number', function ( $number, $order ) {
	$custom = $order->get_meta( '_order_number' );
	return '' !== (string) $custom ? (string) $custom : $number;
}, 10, 2 );

add_filter( 'woocommerce_rest_orders_prepare_object_query', function ( $args, $request ) {
	$wanted = $request->get_param( 'order_number' );
	if ( null === $wanted || '' === $wanted || ! is_scalar( $wanted ) ) {
		return $args; // ignore arrays/objects (?order_number[]=...): only one plain number is looked up
	}
	$clause = array(
		'key'     => '_order_number',
		'value'   => sanitize_text_field( (string) $wanted ),
		'compare' => '=',
	);
	// Add to any meta_query another filter already set, instead of replacing it.
	$existing           = isset( $args['meta_query'] ) && is_array( $args['meta_query'] ) ? $args['meta_query'] : array();
	$args['meta_query'] = $existing ? array( 'relation' => 'AND', $existing, $clause ) : array( $clause );
	return $args;
}, 10, 2 );
