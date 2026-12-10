<?php
/** Copy OUTSIDE public_html as /home/ACCOUNT/.ezar-seo-config.php. Never publish this file. */
return [
    'secret' => 'REPLACE_WITH_THE_SITE_SPECIFIC_KEY_FROM_THE_DOWNLOADED_PACKAGE',
    'storage' => __DIR__ . '/.ezar-seo-data',
    'siteUrl' => 'https://customer.example',
    'siteName' => 'Web sitesi',
    // This new-folder route needs no change to the site's existing root .htaccess.
    'publicUrlBase' => 'https://customer.example/seo-connector/icerik',
    // Optional measurement, supplied privately per project. Leave all three empty until configured.
    'trackingSiteId' => '',
    'trackingKey' => '',
    'trackingBaseUrl' => '',
];
