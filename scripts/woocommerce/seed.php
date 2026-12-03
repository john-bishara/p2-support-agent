<?php
/**
 * Seeds the local test store with the fixture shop: fixtures/products.json and fixtures/orders.json (same SKUs,
 * prices, stock, order numbers, dates, customers, totals and tracking). Run by scripts/seed_woocommerce.py:
 *   wp eval-file /seed/seed.php
 * Idempotent: products are found by SKU and orders by `_order_number`, and are not created twice.
 *
 * Where each fixture field goes (WooCommerce REST v3 names; api/src/support_agent/woocommerce.py maps them back):
 *   product: sku, name (= name_de), description (= description_de), regular_price, categories[0].slug,
 *            manage_stock + stock_quantity + stock_status; meta _name_en, _description_en (core has no translations)
 *   order:   meta _order_number (the shop's order number; WooCommerce assigns its own ids), date_created,
 *            billing first/last name (company for B2B), email, phone, line_items, shipping_lines, total,
 *            status (processing | completed | cancelled | refunded), meta _shipment_status (the fixture status:
 *            core WooCommerce has no "shipped"/"delivered"/"returned"), and the tracking meta _tracking_carrier,
 *            _tracking_number, _shipped_at, _estimated_delivery, _delivered_at (core has no tracking fields).
 */

defined( 'ABSPATH' ) || exit;

add_filter( 'pre_wp_mail', '__return_false' );                       // no order e-mails
add_filter( 'woocommerce_can_reduce_order_stock', '__return_false' ); // stock comes from the fixture only

$products_json = json_decode( file_get_contents( '/fixtures/products.json' ), true );
$orders_json   = json_decode( file_get_contents( '/fixtures/orders.json' ), true );

const CORE_STATUS = array(
	'processing' => 'processing',
	'shipped'    => 'completed',
	'delivered'  => 'completed',
	'cancelled'  => 'cancelled',
	'returned'   => 'refunded',
);

function seed_category( $slug ) {
	$term = get_term_by( 'slug', $slug, 'product_cat' );
	if ( $term ) {
		return (int) $term->term_id;
	}
	$created = wp_insert_term( $slug, 'product_cat', array( 'slug' => $slug ) );
	return (int) $created['term_id'];
}

function seed_product( $p ) {
	$id      = wc_get_product_id_by_sku( $p['sku'] );
	$product = $id ? wc_get_product( $id ) : new WC_Product_Simple();
	$product->set_sku( $p['sku'] );
	$product->set_name( $p['name_de'] );
	$product->set_description( $p['description_de'] );
	$product->set_regular_price( number_format( $p['price_eur'], 2, '.', '' ) );
	$product->set_category_ids( array( seed_category( $p['category'] ) ) );
	$product->set_manage_stock( true );
	$product->set_stock_quantity( (int) $p['stock_qty'] );
	$product->set_stock_status( $p['in_stock'] ? 'instock' : 'outofstock' );
	$product->set_status( 'publish' );
	$product->update_meta_data( '_name_en', $p['name_en'] );
	$product->update_meta_data( '_description_en', $p['description_en'] );
	return $product->save();
}

function seed_find_order( $number ) {
	// Plain scan (60 orders): works the same with HPOS and the legacy posts storage.
	foreach ( wc_get_orders( array( 'limit' => -1, 'status' => 'any' ) ) as $order ) {
		if ( (string) $order->get_meta( '_order_number' ) === (string) $number ) {
			return $order;
		}
	}
	return null;
}

function seed_order( $o, $product_ids ) {
	if ( seed_find_order( $o['order_id'] ) ) {
		return 'exists';
	}
	$order = wc_create_order( array( 'created_via' => 'fixture-seed' ) );
	foreach ( $o['items'] as $item ) {
		$order->add_product( wc_get_product( $product_ids[ $item['sku'] ] ), (int) $item['qty'] );
	}
	if ( $o['shipping_eur'] > 0 ) {
		$ship = new WC_Order_Item_Shipping();
		$ship->set_method_title( 'Versand' );
		$ship->set_method_id( 'flat_rate' );
		$ship->set_total( number_format( $o['shipping_eur'], 2, '.', '' ) );
		$order->add_item( $ship );
	}
	$name = $o['customer']['name'];
	if ( $o['is_b2b'] ) {
		$order->set_billing_company( $name );
	} else {
		$parts = explode( ' ', $name, 2 );
		$order->set_billing_first_name( $parts[0] );
		$order->set_billing_last_name( $parts[1] ?? '' );
	}
	$order->set_billing_email( $o['customer']['email'] );
	$order->set_billing_phone( $o['customer']['phone'] );
	$order->set_billing_country( 'DE' );
	$order->set_currency( 'EUR' );
	$order->calculate_totals( false );
	$order->set_date_created( $o['created_at'] . 'T12:00:00+00:00' );
	$order->update_meta_data( '_order_number', $o['order_id'] );
	$order->update_meta_data( '_shipment_status', $o['status'] );
	$order->update_meta_data( '_tracking_carrier', (string) $o['carrier'] );
	foreach ( array(
		'_tracking_number'    => 'tracking_id',
		'_shipped_at'         => 'shipped_at',
		'_estimated_delivery' => 'estimated_delivery',
		'_delivered_at'       => 'delivered_at',
	) as $meta => $field ) {
		if ( null !== $o[ $field ] ) {
			$order->update_meta_data( $meta, $o[ $field ] );
		}
	}
	$order->set_status( CORE_STATUS[ $o['status'] ] );
	$order->save();
	return 'created';
}

$product_ids = array();
foreach ( $products_json as $p ) {
	$product_ids[ $p['sku'] ] = seed_product( $p );
}
$counts = array( 'created' => 0, 'exists' => 0 );
foreach ( $orders_json as $o ) {
	$counts[ seed_order( $o, $product_ids ) ]++;
}
// Status changes (e.g. cancelled, refunded) may restock items: set the fixture stock again at the end.
foreach ( $products_json as $p ) {
	seed_product( $p );
}
echo wp_json_encode( array( 'products' => count( $product_ids ), 'orders' => $counts ) ) . "\n";
