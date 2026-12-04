<?php
/**
 * Creates a READ-ONLY WooCommerce REST key for the support agent in the local test store and prints it as JSON.
 * Run by scripts/seed_woocommerce.py, which writes it to data/woocommerce_local.json (gitignored). Any earlier key
 * with the same description is deleted first (WooCommerce stores only a hash of the consumer key).
 */

defined( 'ABSPATH' ) || exit;

global $wpdb;
$table       = $wpdb->prefix . 'woocommerce_api_keys';
$description = 'support-agent read-only (local test store)';
$wpdb->delete( $table, array( 'description' => $description ) );

$consumer_key    = 'ck_' . wc_rand_hash();
$consumer_secret = 'cs_' . wc_rand_hash(); // pragma: allowlist secret - generated at run time, never stored in git
$wpdb->insert( $table, array(
	'user_id'         => 1,
	'description'     => $description,
	'permissions'     => 'read',
	'consumer_key'    => wc_api_hash( $consumer_key ),
	'consumer_secret' => $consumer_secret,
	'truncated_key'   => substr( $consumer_key, -7 ),
) );
echo wp_json_encode( array( 'consumer_key' => $consumer_key, 'consumer_secret' => $consumer_secret ) ) . "\n";
